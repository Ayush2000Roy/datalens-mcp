import json
from typing import Any, Literal

from mcp.types import Tool
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax

RiskLevel = Literal["low", "medium", "high"]


def classify_risk(tool: Tool) -> RiskLevel:
    """Derive risk tier from MCP ToolAnnotations (fail-safe defaults to high)."""
    ann = tool.annotations
    if ann and ann.read_only_hint is True:
        return "low"
    if ann and ann.destructive_hint is False:
        return "medium"
    return "high"


def request_human_approval(
    tool: Tool,
    args: dict[str, Any],
    console: Console,
    dry_run: bool = False,
) -> tuple[bool, str, RiskLevel]:
    risk = classify_risk(tool)
    if risk == "low":
        return True, "auto-approved (read-only)", risk

    if dry_run:
        return False, "blocked by --dry-run mode", risk

    color = "yellow" if risk == "medium" else "red"
    formatted_json = Syntax(json.dumps(args, indent=2), "json", theme="monokai")
    console.print(
        Panel(
            formatted_json,
            title=f"[bold {color}]APPROVAL FOR [{risk.upper()} RISK] -> {tool.name}[/bold {color}]",
            border_style=color,
        )
    )

    if risk == "medium":
        prompt = "[bold yellow]Approve this action? [y/N]: [/bold yellow]"
        choice = console.input(prompt).strip().lower()
        approved = choice in {"y", "yes"}
    else:
        prompt = "[bold red]Type APPROVE to execute this write action: [/bold red]"
        choice = console.input(prompt).strip()
        approved = choice == "APPROVE"

    if approved:
        return True, "approved by user", risk

    reason = console.input("[dim]Optional reason for denial (Enter to skip): [/dim]").strip()
    return False, reason or "denied by user", risk