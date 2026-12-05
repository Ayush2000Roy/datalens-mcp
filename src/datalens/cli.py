import argparse
import asyncio
import os
import sys
from typing import Any

from mcp import Client, StdioServerParameters
from openai import AsyncOpenAI
from rich.console import Console
from rich.markup import escape

from datalens.agent import SYSTEM_PROMPT, mcp_tool_to_openai_schema, run_turn
from datalens.config import Settings, load_settings
from datalens.tracer import TraceLogger


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="datalens",
        description="Governed local SQL and CSV analytics agent powered by MCP.",
    )
    parser.add_argument("--data-dir", type=str, default=None, help="Directory with .db/.csv files")
    parser.add_argument("--model", type=str, default=None, help="Override LLM_MODEL from .env")
    parser.add_argument("--max-steps", type=int, default=8, help="Max tool iterations per turn")
    parser.add_argument("--dry-run", action="store_true", help="Block all medium/high-risk writes")
    parser.add_argument("--no-seed", action="store_true", help="Do not create sample data files")
    return parser.parse_args()


async def run_cli(settings: Settings, dry_run: bool = False) -> None:
    console = Console()
    if not settings.api_key:
        console.print("[bold red]Missing LLM_API_KEY.[/bold red] Copy .env.example to .env first.")
        sys.exit(1)

    llm = AsyncOpenAI(api_key=settings.api_key, base_url=settings.base_url)
    tracer = TraceLogger(settings.trace_dir)

    server_env = os.environ.copy()
    server_env["DATALENS_DATA_DIR"] = str(settings.data_dir)
    server_env["DATALENS_SEED"] = "1" if settings.seed_data else "0"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "datalens.mcp_server"],
        env=server_env,
    )

    async with Client(server_params) as mcp_client:
        tools_response = await mcp_client.list_tools()
        tool_map = {t.name: t for t in tools_response.tools}
        openai_tools = [mcp_tool_to_openai_schema(t) for t in tools_response.tools]

        messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]

        console.print(f"[bold green]DataLens ready[/bold green] (model: {escape(settings.model)})")
        console.print(f"[cyan]MCP tools ({len(tool_map)}):[/cyan] {', '.join(tool_map)}")
        console.print(f"[blue]Data dir:[/blue] {escape(str(settings.data_dir))}")
        console.print(f"[blue]Trace log:[/blue] {escape(str(tracer.filepath))}")
        if dry_run:
            console.print("[yellow]Dry-run mode active: all write tools will be blocked.[/yellow]")
        console.print("[dim]Commands: /reset to clear memory, exit to quit.[/dim]\n")

        while True:
            try:
                user_input = console.input("[bold magenta]You>[/bold magenta] ").strip()
            except (KeyboardInterrupt, EOFError):
                console.print("\n[dim]Exiting.[/dim]")
                break

            if not user_input:
                continue
            if user_input.lower() in {"exit", "quit"}:
                break
            if user_input.lower() == "/reset":
                messages = [{"role": "system", "content": SYSTEM_PROMPT}]
                tracer.log("session_reset", {})
                console.print("[dim]Conversation memory cleared.[/dim]\n")
                continue

            messages.append({"role": "user", "content": user_input})
            tracer.log("user_input", {"content": user_input})

            try:
                await run_turn(
                    llm=llm,
                    model=settings.model,
                    messages=messages,
                    mcp_client=mcp_client,
                    tool_map=tool_map,
                    openai_tools=openai_tools,
                    tracer=tracer,
                    console=console,
                    max_steps=settings.max_steps,
                    max_history=settings.max_history_messages,
                    dry_run=dry_run,
                )
            except Exception as exc:
                messages.pop()
                tracer.log("turn_error", {"error": str(exc)})
                console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
            console.print()


def entrypoint() -> None:
    args = parse_args()
    settings = load_settings(
        data_dir=args.data_dir,
        model_override=args.model,
        max_steps=args.max_steps,
        seed_data=not args.no_seed,
    )
    asyncio.run(run_cli(settings, dry_run=args.dry_run))


if __name__ == "__main__":
    entrypoint()