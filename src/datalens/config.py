import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    api_key: str
    base_url: str | None
    model: str
    data_dir: Path
    trace_dir: Path
    max_steps: int = 8
    max_history_messages: int = 30
    seed_data: bool = True


def load_settings(
    data_dir: str | None = None,
    model_override: str | None = None,
    max_steps: int = 8,
    seed_data: bool = True,
) -> Settings:
    load_dotenv()
    cwd = Path.cwd().resolve()
    resolved_data = Path(data_dir).resolve() if data_dir else (cwd / "data")
    resolved_traces = cwd / "traces"

    return Settings(
        api_key=os.getenv("LLM_API_KEY", ""),
        base_url=os.getenv("LLM_BASE_URL") or None,
        model=model_override or os.getenv("LLM_MODEL", "gemini-4-hydrogen"),
        data_dir=resolved_data,
        trace_dir=resolved_traces,
        max_steps=max_steps,
        seed_data=seed_data,
    )