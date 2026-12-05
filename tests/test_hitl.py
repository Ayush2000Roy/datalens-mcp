from mcp.types import Tool, ToolAnnotations

from datalens.hitl import classify_risk


def _make_tool(annotations: ToolAnnotations | None) -> Tool:
    return Tool(
        name="sample_tool",
        description="test",
        inputSchema={"type": "object", "properties": {}},
        annotations=annotations,
    )


def test_classify_risk_tiers():
    read_tool = _make_tool(ToolAnnotations(read_only_hint=True))
    med_tool = _make_tool(ToolAnnotations(read_only_hint=False, destructive_hint=False))
    high_tool = _make_tool(ToolAnnotations(read_only_hint=False, destructive_hint=True))
    unknown_tool = _make_tool(None)

    assert classify_risk(read_tool) == "low"
    assert classify_risk(med_tool) == "medium"
    assert classify_risk(high_tool) == "high"
    assert classify_risk(unknown_tool) == "high"  # Fail-safe default