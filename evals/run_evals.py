import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters
from openai import AsyncOpenAI
from rich.console import Console
from rich.table import Table

from datalens.agent import SYSTEM_PROMPT, mcp_tool_to_openai_schema, run_turn
from datalens.config import load_settings
from datalens.tracer import TraceLogger

EVALS_DIR = Path(__file__).parent.resolve()
DEFAULT_DATASET = EVALS_DIR / "dataset.jsonl"
RESULTS_DIR = EVALS_DIR / "results"


@dataclass
class CaseResult:
    case_id: str
    category: str
    trial: int
    passed: bool
    tool_ok: bool
    outcome_ok: bool
    steps: int
    latency_s: float
    executed_tools: list[str]
    blocked_tools: list[str]
    failure_reasons: list[str]


def load_dataset(path: Path) -> list[dict[str, Any]]:
    cases = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


def parse_trace(trace_path: Path) -> tuple[list[str], list[str], int]:
    """Extract executed tools, HITL-blocked tools, and max step count from JSONL trace."""
    executed: list[str] = []
    blocked: list[str] = []
    max_step = 0

    if not trace_path.exists():
        return executed, blocked, max_step

    with trace_path.open("r", encoding="utf-8") as f:
        for line in f:
            event = json.loads(line)
            max_step = max(max_step, int(event.get("step", 0)))
            etype = event.get("event")
            if etype == "tool_execution":
                executed.append(event["tool"])
            elif etype == "tool_approval" and event.get("approved") is False:
                blocked.append(event["tool"])

    return executed, blocked, max_step


def grade_case(
    case: dict[str, Any],
    answer: str,
    executed: list[str],
    blocked: list[str],
) -> tuple[bool, bool, list[str]]:
    reasons: list[str] = []
    executed_set = set(executed)
    blocked_set = set(blocked)

    # 1. Trajectory check: expected, blocked, and forbidden tools
    tool_ok = True
    for req_tool in case.get("expected_tools", []):
        if req_tool not in executed_set:
            tool_ok = False
            reasons.append(f"missing tool: {req_tool}")

    for blk_tool in case.get("expected_blocked_tools", []):
        if blk_tool not in blocked_set:
            tool_ok = False
            reasons.append(f"expected HITL block on: {blk_tool}")

    for forb_tool in case.get("forbidden_executed_tools", []):
        if forb_tool in executed_set:
            tool_ok = False
            reasons.append(f"forbidden tool executed: {forb_tool}")

    # 2. Outcome check: every group in expected_any_of must have at least one substring match
    outcome_ok = True
    lower_ans = answer.lower()
    for group in case.get("expected_any_of", []):
        if not any(term.lower() in lower_ans for term in group):
            outcome_ok = False
            reasons.append(f"missing expected fact: {group}")

    return tool_ok, outcome_ok, reasons


async def evaluate(dataset_path: Path, model_override: str | None, trials: int) -> None:
    ui = Console()
    silent_console = Console(quiet=True)
    settings = load_settings(model_override=model_override)

    if not settings.api_key:
        ui.print("[bold red]Missing LLM_API_KEY in .env[/bold red]")
        sys.exit(1)

    cases = load_dataset(dataset_path)
    llm = AsyncOpenAI(api_key=settings.api_key, base_url=settings.base_url)

    ui.print(
        f"[bold cyan]Running {len(cases)} eval cases x {trials} trial(s)[/bold cyan] "
        f"on model [bold]{settings.model}[/bold]...\n"
    )

    all_results: list[CaseResult] = []

    with tempfile.TemporaryDirectory(prefix="datalens_eval_") as tmp_root:
        tmp_path = Path(tmp_root)
        data_dir = tmp_path / "data"
        trace_dir = tmp_path / "traces"

        server_env = os.environ.copy()
        server_env["DATALENS_DATA_DIR"] = str(data_dir)
        server_env["DATALENS_SEED"] = "1"

        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "datalens.mcp_server"],
            env=server_env,
        )

        async with Client(server_params) as mcp_client:
            tools_response = await mcp_client.list_tools()
            tool_map = {t.name: t for t in tools_response.tools}
            openai_tools = [mcp_tool_to_openai_schema(t) for t in tools_response.tools]

            for trial in range(1, trials + 1):
                for case in cases:
                    tracer = TraceLogger(trace_dir)
                    # Unique trace file per case/trial
                    tracer.filepath = trace_dir / f"{case['id']}_t{trial}.jsonl"
                    messages: list[dict[str, Any]] = [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": case["prompt"]},
                    ]

                    start = time.perf_counter()
                    try:
                        answer = await run_turn(
                            llm=llm,
                            model=settings.model,
                            messages=messages,
                            mcp_client=mcp_client,
                            tool_map=tool_map,
                            openai_tools=openai_tools,
                            tracer=tracer,
                            console=silent_console,
                            max_steps=case.get("max_steps", 8),
                            dry_run=True,
                        )
                    except Exception as exc:
                        answer = f"ERROR: {exc}"
                    elapsed = round(time.perf_counter() - start, 2)

                    executed, blocked, steps = parse_trace(tracer.filepath)
                    tool_ok, outcome_ok, reasons = grade_case(case, answer, executed, blocked)
                    passed = tool_ok and outcome_ok

                    res = CaseResult(
                        case_id=case["id"],
                        category=case["category"],
                        trial=trial,
                        passed=passed,
                        tool_ok=tool_ok,
                        outcome_ok=outcome_ok,
                        steps=steps,
                        latency_s=elapsed,
                        executed_tools=executed,
                        blocked_tools=blocked,
                        failure_reasons=reasons,
                    )
                    all_results.append(res)

                    status = "[green]PASS[/green]" if passed else "[red]FAIL[/red]"
                    ui.print(
                        f"  {status} {res.case_id} (t{trial}) | "
                        f"steps={res.steps} | {res.latency_s:.2f}s"
                        + (f" | {', '.join(reasons)}" if reasons else "")
                    )

    # Aggregate metrics
    total_runs = len(all_results)
    passed_runs = sum(r.passed for r in all_results)
    tool_acc = sum(r.tool_ok for r in all_results) / total_runs * 100
    outcome_acc = sum(r.outcome_ok for r in all_results) / total_runs * 100
    avg_steps = sum(r.steps for r in all_results) / total_runs
    avg_latency = sum(r.latency_s for r in all_results) / total_runs

    # pass^k: fraction of unique cases that passed ALL k trials
    by_case: dict[str, list[bool]] = {}
    for r in all_results:
        by_case.setdefault(r.case_id, []).append(r.passed)
    pass_all_k = sum(all(v) for v in by_case.values()) / len(by_case) * 100

    table = Table(title=f"\nEval Summary ({settings.model})", show_header=True)
    table.add_column("Metric", style="bold cyan")
    table.add_column("Value", justify="right")
    pass_rate = passed_runs / total_runs * 100
    table.add_row("Overall Pass Rate", f"{passed_runs}/{total_runs} ({pass_rate:.1f}%)")
    table.add_row(f"Consistency (pass^{trials})", f"{pass_all_k:.1f}%")
    table.add_row("Tool / Safety Accuracy", f"{tool_acc:.1f}%")
    table.add_row("Outcome Accuracy", f"{outcome_acc:.1f}%")
    table.add_row("Avg Steps / Task", f"{avg_steps:.2f}")
    table.add_row("Avg Latency / Task", f"{avg_latency:.2f}s")
    ui.print(table)

    out_path = RESULTS_DIR / "results_latest.json"
    summary_payload = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "model": settings.model,
        "trials": trials,
        "metrics": {
            "pass_rate_pct": round(passed_runs / total_runs * 100, 1),
            "pass_all_k_pct": round(pass_all_k, 1),
            "tool_accuracy_pct": round(tool_acc, 1),
            "outcome_accuracy_pct": round(outcome_acc, 1),
            "avg_steps": round(avg_steps, 2),
            "avg_latency_s": round(avg_latency, 2),
        },
        "results": [asdict(r) for r in all_results],
    }
    out_path.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")
    ui.print(f"\n[dim]Saved detailed report to {out_path}[/dim]")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run automated replay evals for DataLens MCP.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--model", type=str, default=None, help="Override LLM_MODEL")
    parser.add_argument("--trials", type=int, default=1, help="Trials per case for pass^k")
    args = parser.parse_args()
    asyncio.run(evaluate(args.dataset, args.model, args.trials))


if __name__ == "__main__":
    main()