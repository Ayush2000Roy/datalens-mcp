import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class TraceLogger:
    """Append-only JSONL logger for auditing turns, tool calls, and HITL decisions."""

    def __init__(self, trace_dir: Path) -> None:
        trace_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        self.filepath = trace_dir / f"session_{ts}.jsonl"

    def log(self, event_type: str, payload: dict[str, Any]) -> None:
        record = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "event": event_type,
            **payload,
        }
        with self.filepath.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")