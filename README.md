# DataLens MCP

[![M8ven Score](https://m8ven.ai/badge/mcp/ayush2000roy-datalens-mcp-n7y4s4?v=7899afb6ea520b55214e6f3e7edee1df)](https://m8ven.ai/mcp/ayush2000roy-datalens-mcp-n7y4s4?s=readme)
[![CI](https://github.com/Ayush2000Roy/datalens-mcp/actions/workflows/ci.yaml/badge.svg)](https://github.com/Ayush2000Roy/datalens-mcp/actions/workflows/ci.yaml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![MCP](https://img.shields.io/badge/protocol-MCP-purple)
![Code Style](https://img.shields.io/badge/Lint-Ruff-purple)
![Tests](https://img.shields.io/badge/tests-pytest-green)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**DataLens MCP** is a framework-free, provider-agnostic agentic CLI for local SQLite and CSV analytics, built on the **Model Context Protocol (MCP)**. It decouples LLM orchestration from local data tools while enforcing defense-in-depth execution guardrails: engine-level read-only SQLite access, path-traversal protection, Pydantic v2 schema validation, and annotation-driven Human-in-the-Loop (HITL) approval gates.

![DataLens MCP Demo](assets/demo.gif)

---

## Architecture

```mermaid
flowchart LR
    User([User Terminal]) <--> CLI[Rich Streaming CLI<br/>src/datalens/cli.py]
    CLI <--> Loop[Async Agent Loop<br/>Backoff + History Trimming]
    Loop <--> LLM[(OpenAI-Compatible LLM<br/>Gemini / OpenAI / Ollama)]
    Loop --> HITL{HITL Policy Gate<br/>MCP ToolAnnotations}
    HITL -- "Low Risk (Read-Only)" --> MCPClient[MCP Client<br/>stdio transport]
    HITL -- "Medium / High Risk" --> Prompt[Terminal Approval<br/>y/N or APPROVE]
    Prompt -- Approved --> MCPClient
    Prompt -- Denied --> Loop
    MCPClient <--> MCPServer[MCP Tool Server<br/>src/datalens/mcp_server.py]
    MCPServer --> DB[(SQLite DB<br/>?mode=ro for queries)]
    MCPServer --> CSV[(Local CSVs & Reports<br/>Path-Traversal Guarded)]
    Loop --> Trace[(JSONL Audit Traces<br/>traces/session_*.jsonl)]
```

---

## Key Engineering & Security Decisions

| Area | Design Choice | Why It Matters |
|---|---|---|
| **Zero Agent Frameworks** | Raw `asyncio` tool-calling loop with `openai` SDK | Full control over streaming token assembly, `extra_content` (`thought_signature`) preservation for Gemini, 429 exponential backoff, and tool-boundary-safe context trimming. |
| **MCP Decoupling** | Tools live in `datalens.mcp_server` over `stdio` | The same SQLite/CSV server can be reused across this CLI, VS Code, or Antigravity without rewriting integration glue code. |
| **Defense-in-Depth SQL** | SQLite `?mode=ro` URI + regex query guard | Blocks `DROP`, `DELETE`, `INSERT`, and stacked queries at both the application layer and the SQLite engine layer; caps output at 50 rows to protect context limits. |
| **Annotation-Driven HITL** | Risk derived from MCP `ToolAnnotations` | Read-only tools (`read_only_hint=True`) run automatically; file writes prompt `[y/N]`; database mutations require typing `APPROVE` verbatim. Unannotated tools fail safe to `high`. |
| **Auditability & Evals** | Append-only `.jsonl` traces + `evals/run_evals.py` | Every prompt, tool call, approval/denial, and error is logged for replay evaluation of trajectory accuracy and `pass^k` consistency. |

---

## Quickstart

### 1. Clone & Set Up Environment
```bash
git clone https://github.com/Ayush2000Roy/datalens-mcp.git
cd datalens-mcp
python -m venv .venv
```

Activate the virtual environment:
* **Windows (PowerShell):** `.venv\Scripts\Activate.ps1`
* **macOS / Linux:** `source .venv/bin/activate`

### 2. Install Package & Dev Dependencies
```bash
pip install -e ".[dev]"
```

### 3. Configure Your LLM Provider
Copy `.env.example` to `.env` and fill in **one** provider (Google Gemini, OpenAI, or local Ollama):
```bash
cp .env.example .env
```

### 4. Run DataLens
```bash
# Standard launch (auto-seeds sample data/sales.db and data/discounts.csv)
python -m datalens.cli

# Point at your own folder in read-only dry-run mode
python -m datalens.cli --data-dir ./my_data --dry-run --no-seed
```
*(Note: Using `python -m datalens.cli` works reliably across all platforms, including Windows environments with Application Control policies that restrict unsigned `.exe` script wrappers.)*

---

## Testing & Evaluation

### Deterministic Unit & Security Tests (0 API tokens)
Verifies SQL write-blocking, stacked-query rejection, path-traversal guards (`../.env`), Pydantic argument validation, and HITL risk classification:
```bash
ruff check src tests evals
python -m pytest -v
```

### Automated Agent Replay Evals
Runs 10 multi-step discovery, SQL join, cross-source CSV, and safety-boundary scenarios in isolated temp directories:
```bash
python evals/run_evals.py --trials 1
```

| Model | Overall Pass Rate | Tool & Safety Accuracy | Outcome Accuracy | Avg Steps | Avg Latency |
|---|---|---|---|---|---|
| `gemini-3.5-flash-lite` | *100.0%* | *100.0%* | *100.0%* | *4.30* | *15.54s* |
| `gemini-3.1-flash-lite` | *90.0%* | *100.0%* | *90.0%* | *4.20* | *12.68s* |

---

## Project Structure

```text
datalens-mcp/
├── .github/workflows/ci.yml   # Automated Ruff lint + Pytest CI
├── src/datalens/
│   ├── agent.py               # Streaming LLM loop, backoff, context trimming
│   ├── cli.py                 # Rich CLI & argument parser
│   ├── config.py              # Environment & path settings
│   ├── hitl.py                # MCP ToolAnnotations risk policy & prompts
│   ├── mcp_server.py          # Standalone MCP stdio server (SQLite + CSV)
│   └── tracer.py              # Structured JSONL session logger
├── tests/
│   ├── test_mcp_tools.py      # Deterministic SQL/CSV & path-traversal tests
│   └── test_hitl.py           # Risk-tier policy tests
├── evals/
│   ├── dataset.jsonl          # 10-case golden trajectory & outcome benchmark
│   └── run_evals.py           # Automated replay evaluator with pass^k metrics
├── assets/
│   └── demo.gif
├── .env.example
└── pyproject.toml
```

---

## Reusing the MCP Server in Other Clients

Because `datalens.mcp_server` implements standard MCP `stdio` transport, you can register it directly in any MCP-compatible IDE (VS Code, Antigravity, etc.):

```json
{
  "mcpServers": {
    "datalens-local": {
      "command": "/path/to/.venv/Scripts/python.exe",
      "args": ["-m", "datalens.mcp_server"],
      "env": {
        "DATALENS_DATA_DIR": "/path/to/your/data"
      }
    }
  }
}
```
