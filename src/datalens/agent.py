import asyncio
import json
import random
from typing import Any

from mcp import Client
from mcp.types import TextContent, Tool
from openai import AsyncOpenAI, RateLimitError
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel

from datalens.hitl import request_human_approval
from datalens.tracer import TraceLogger

SYSTEM_PROMPT = (
    "You are DataLens, a local data analysis assistant connected to an MCP tool server. "
    "Always inspect available files and database schemas before writing SQL. "
    "Never guess numbers—verify facts with tools. "
    "If a write tool is denied by the user, acknowledge the denial and do not retry unless asked."
)


def mcp_tool_to_openai_schema(tool: Tool) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema,
        },
    }


def unpack_mcp_result(call_result: Any) -> Any:
    if not call_result.is_error and call_result.structured_content is not None:
        return call_result.structured_content

    text_parts = [block.text for block in call_result.content if isinstance(block, TextContent)]
    joined = "\n".join(text_parts)
    if call_result.is_error:
        return {"error": joined or "MCP tool returned an error."}
    return {"output": joined}


def trim_history(messages: list[dict[str, Any]], max_messages: int = 30) -> None:
    """Trim oldest turns while preserving system prompt and never splitting tool call pairs."""
    if len(messages) <= max_messages:
        return
    system_msg = messages[0]
    tail = messages[-(max_messages - 1) :]
    # Advance start index until we land on a clean user turn (avoid orphaned tool results)
    start_idx = 0
    for idx, msg in enumerate(tail):
        if msg.get("role") == "user":
            start_idx = idx
            break
    messages[:] = [system_msg, *tail[start_idx:]]


def _render_agent_panel(markdown_text: str) -> Panel:
    return Panel(
        Markdown(markdown_text),
        title="[bold green]DataLens[/bold green]",
        border_style="green",
        padding=(1, 2),
    )


async def stream_llm_with_backoff(
    llm: AsyncOpenAI,
    model: str,
    messages: list[dict[str, Any]],
    openai_tools: list[dict[str, Any]],
    console: Console,
    max_retries: int = 5,
) -> dict[str, Any]:
    stream = None
    for attempt in range(max_retries):
        try:
            stream = await llm.chat.completions.create(
                model=model,
                messages=messages,
                tools=openai_tools,
                stream=True,
            )
            break
        except RateLimitError as exc:
            if attempt == max_retries - 1:
                raise
            retry_after = exc.response.headers.get("retry-after") if exc.response else None
            wait_s = (
                float(retry_after)
                if retry_after
                else (2 ** (attempt + 1)) + random.uniform(0.5, 2.0)
            )
            console.print(
                f"  [yellow][Rate limit 429][/yellow] Waiting {wait_s:.1f}s "
                f"(retry {attempt + 1}/{max_retries})..."
            )
            await asyncio.sleep(wait_s)

    content_parts: list[str] = []
    tool_calls_by_index: dict[int, dict[str, Any]] = {}
    live: Live | None = None

    try:
        async for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta

            if delta.content:
                content_parts.append(delta.content)
                panel = _render_agent_panel("".join(content_parts))
                if live is None:
                    live = Live(
                        panel,
                        console=console,
                        refresh_per_second=12,
                        vertical_overflow="visible",
                    )
                    live.start()
                else:
                    live.update(panel)

            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index if tc.index is not None else len(tool_calls_by_index)
                    if idx not in tool_calls_by_index:
                        tool_calls_by_index[idx] = {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        }
                    entry = tool_calls_by_index[idx]
                    if tc.id:
                        entry["id"] = tc.id
                    extra = getattr(tc, "extra_content", None) or (tc.model_extra or {}).get(
                        "extra_content"
                    )
                    if extra:
                        entry["extra_content"] = extra
                    if tc.function:
                        if tc.function.name:
                            entry["function"]["name"] += tc.function.name
                        if tc.function.arguments:
                            entry["function"]["arguments"] += tc.function.arguments
    finally:
        if live is not None:
            live.stop()

    assistant_msg: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(content_parts) or None,
    }
    if tool_calls_by_index:
        assistant_msg["tool_calls"] = [
            tool_calls_by_index[i] for i in sorted(tool_calls_by_index)
        ]
    return assistant_msg


async def run_turn(
    llm: AsyncOpenAI,
    model: str,
    messages: list[dict[str, Any]],
    mcp_client: Client,
    tool_map: dict[str, Tool],
    openai_tools: list[dict[str, Any]],
    tracer: TraceLogger,
    console: Console,
    max_steps: int = 8,
    max_history: int = 30,
    dry_run: bool = False,
) -> str:
    trim_history(messages, max_messages=max_history)

    for step in range(1, max_steps + 1):
        assistant_msg = await stream_llm_with_backoff(
            llm, model, messages, openai_tools, console
        )
        messages.append(assistant_msg)

        tool_calls = assistant_msg.get("tool_calls")
        if not tool_calls:
            final_text = assistant_msg.get("content") or ""
            tracer.log("assistant_response", {"step": step, "content": final_text})
            return final_text

        for call in tool_calls:
            fn_name = call["function"]["name"]
            raw_args = call["function"]["arguments"] or "{}"
            try:
                fn_args = json.loads(raw_args)
            except json.JSONDecodeError as exc:
                result: Any = {"error": f"Invalid JSON arguments: {exc}"}
                tracer.log("tool_error", {"step": step, "tool": fn_name, "error": result["error"]})
            else:
                tool = tool_map.get(fn_name)
                if not tool:
                    result = {"error": f"Unknown tool: {fn_name}"}
                else:
                    approved, note, risk = request_human_approval(
                        tool, fn_args, console, dry_run=dry_run
                    )
                    tracer.log(
                        "tool_approval",
                        {
                            "step": step,
                            "tool": fn_name,
                            "risk": risk,
                            "approved": approved,
                            "note": note,
                        },
                    )
                    if not approved:
                        result = {"status": "rejected_by_user", "reason": note}
                        console.print(
                            f"  [dim][Step {step}][/dim] [red]{fn_name} -> blocked ({note})[/red]"
                        )
                    else:
                        console.print(
                            f"  [dim][Step {step}][/dim] [cyan]MCP call[/cyan] -> "
                            f"[bold]{fn_name}[/bold]({fn_args})"
                        )
                        mcp_result = await mcp_client.call_tool(fn_name, fn_args)
                        result = unpack_mcp_result(mcp_result)
                        tracer.log(
                            "tool_execution",
                            {
                                "step": step,
                                "tool": fn_name,
                                "args": fn_args,
                                "is_error": mcp_result.is_error,
                                "result": result,
                            },
                        )

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(result, default=str),
                }
            )

    msg = "Stopped: reached max_steps without a final answer."
    console.print(f"[bold red]{msg}[/bold red]")
    tracer.log("max_steps_reached", {"max_steps": max_steps})
    return msg