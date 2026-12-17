<div align="center">

# Socratic Coder

**Deterministic sandbox-driven AI coding tutor with code-level anti-spoiler guardrails, anti-greedy counterexample hacking, and MCP support.**

**English** | [简体中文](README.zh-CN.md)

[Product Page](https://kethermetatron.github.io/socratic-coder/) · [Quick Start](#quick-start) · [MCP Integration](#mcp-plugin-integration) · [Architecture](#architecture--development)

</div>

---

Socratic Coder pairs a **zero-Docker isolated Python sandbox** with a **hard-coded L1–L4 anti-spoiler state machine** and an **adversarial counterexample hacker**. Every pass/fail verdict comes deterministically from real test execution — never LLM guesswork — guiding learners to diagnose and fix their own bugs rather than copying generated solutions.

---

## Interface Preview (Real-Machine Dark Mode — LeetCode #14)

### 1. Live End-to-End Walkthrough (LeetCode URL Import → Anti-Spoiler → Sandbox Debug → L4 Pass)

![Socratic Coder live walkthrough](docs/assets/demo-lcp-live.gif)

### 2. One-Click LeetCode Import + 6 Sandbox-Verified Adversarial Hidden Cases

![LeetCode import and adversarial hidden cases](docs/screenshots/ui-leetcode-import.png)

### 3. Code-Level Anti-Spoiler Refusal & Sandbox-Driven Socratic Guidance

![Anti-spoiler L1 refusal](docs/screenshots/ui-anti-spoiler.png)

![Sandbox 5/8 boundary diagnosis](docs/screenshots/ui-buggy-sandbox.png)

### 4. All 8/8 Tests Passing (4.6 ms) & L4 Complexity Review

![All 8/8 passing and L4 review](docs/screenshots/ui-pass-l4.png)

---

## Key Features

### 1. Deterministic Isolated Sandbox (`sandbox.py`)
- **AST Whitelist & Escape Guard**: Permits algorithm stdlib modules (`math`, `collections`, `heapq`, `bisect`, `itertools`, etc.) while blocking dangerous imports, `eval`/`exec`/`open`, and dunder reflection escapes (`__subclasses__`, `__globals__`, etc.).
- **Isolated Subprocess Execution**: Runs student code in `python -I` with a stripped minimal environment (never exposing `LLM_API_KEY` to child processes), captures `stdout` separately so `print()` never corrupts JSON results, enforces a 3-second timeout, and supports both standalone functions and LeetCode `class Solution` methods.
- **Hidden Boundary Protection**: Redacts hidden test inputs and expected values from both the UI and LLM prompts.

### 2. Code-Level Anti-Spoiler State Machine (`L1–L4`) + Guardrail
State transitions are enforced strictly in Python — prompt injection cannot bypass them:

| Stage | Trigger | Pedagogical Policy | Code-Level Guardrail |
| :--- | :--- | :--- | :--- |
| **`L1_CONCEPT`** | Default initial state | High-level direction & failing edge-case category | Blocks all fenced code blocks, `def` signatures & multi-line Python |
| **`L2_LOCATE`** | ≥ 2 distinct failed edits or explicit upgrade | Uses Unified Diff & stderr to pinpoint faulty logic | Blocks all code blocks & implementations; prevents empty-click farming |
| **`L3_PSEUDOCODE`** | ≥ 3 distinct failed edits or explicit upgrade | 2–4 lines of natural-language steps & data structure hints | AST-blocks runnable Python function implementations |
| **`L4_SOLUTION`** | All tests pass OR explicit *Give Up & Reveal* | Complexity analysis, code review, and full reference solution | Unlocked intentionally |

If an LLM draft violates the active stage, `guardrail.py` intercepts it, runs at most one lightweight rewrite, and falls back to a deterministic spoiler-free template if the rewrite still leaks code.

### 3. Anti-Greedy Counterexample Hack (`adversarial.py`)
- **Dynamic Hack (`🎯 构造反例 Hack`)**: Passed public examples with a flawed greedy strategy? Socratic Coder inspects your code, proposes targeted counterexamples (e.g., `coins=[1,3,4], amount=6` against largest-first Coin Change greedy), **dual-executes `student` vs. sandbox-verified `oracle` in isolation**, and only accepts mathematically proven counterexamples.
- **Static Adversarial Enrichment**: Optionally synthesize and sandbox-verify anti-greedy & edge hidden test cases when importing any external problem.

### 4. Standalone Pre-Code Coaching + Open-Source Problem Banks
- **Dedicated Right-Pane Chat**: Ask about problem decomposition, data structures, or boundary traps *before* writing code — zero penalty to attempt counts, full multi-turn memory, full Guardrail enforcement.
- **Open-Source Dataset Importers**: Built-in 6 classic problems plus instant local import for **MBPP / MBPP+**, **HumanEval / HumanEval+**, **LeetCode JSON/JSONL**, and direct **LeetCode CN / Global URL** single-problem fetching.

### 5. OS-Encrypted Local API Keys (No Plaintext `.env`)
- Configure any OpenAI-compatible provider (DeepSeek, OpenAI, Qwen, Ollama, vLLM) via the Web UI sidebar or CLI.
- Credentials are encrypted locally into gitignored `./data/secrets.enc.json` via **Windows DPAPI + Fernet** (bound to your OS account) or an optional **PBKDF2-SHA256 passphrase** — never written to plaintext `.env` files or Git history.

---

## Quick Start

Requires Python 3.11+. All dependencies install strictly inside a project-local `.venv` (zero pollution to system Python or Conda).

```powershell
git clone https://github.com/kethermetatron/socratic-coder.git
cd socratic-coder

# 1-click isolated bootstrap & Web UI launch:
# Windows: double-click Start-Socratic.bat (or run .\Start-Socratic.bat)
# macOS / Linux: ./start.sh

# Or manual isolated virtual environment:
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m socratic_coder.launcher
```

### Encrypted Key Configuration (CLI or Web UI Sidebar)

```powershell
# Save encrypted API credentials (Windows DPAPI + Fernet by default)
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli config set `
  --base-url https://api.deepseek.com/v1 `
  --model deepseek-chat `
  --api-key "sk-your-api-key"

# Inspect masked status
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli config show

# Clear local encrypted credentials
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli config clear
```

### CLI Workflow

```powershell
# List problems & run sandbox-only tests (zero LLM tokens)
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli problems
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli test two_sum --code "def two_sum(nums, target): return [0, 1]"

# Import a public LeetCode problem directly (with optional adversarial hidden cases)
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli import-lc https://leetcode.cn/problems/3sum/ --enrich

# Import local MBPP / HumanEval JSONL benchmarks
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli import-bank data/samples/mbpp_sample.jsonl

# Hack a flawed greedy implementation with sandbox-proven counterexamples
.\.venv\Scripts\python.exe -m socratic_coder.adapters.cli hack lc_coin_change --file greedy.py
```

---

## MCP Plugin Integration

Socratic Coder exposes a `stdio` **FastMCP** server that automatically reads your encrypted local config (no plaintext keys in MCP JSON/YAML).

### Cursor / Claude Desktop

Add to `.cursor/mcp.json` or `%APPDATA%\Claude\claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "socratic-coder": {
      "command": "/path/to/socratic-coder/.venv/Scripts/python.exe",
      "args": ["-m", "socratic_coder.adapters.mcp_server"],
      "env": {
        "DATA_DIR": "/path/to/socratic-coder/data"
      }
    }
  }
}
```

### Exposed MCP Tools (6)
1. `list_problems()` — List bundled and imported problems.
2. `get_problem(problem_id)` — Fetch description, starter code, and public examples (no reference solution).
3. `run_code_tests(problem_id, code)` — Execute code in the AST-guarded isolated sandbox.
4. `submit_for_socratic_review(session_id, problem_id, code, user_question="")` — Full loop: Sandbox → Diff → L1–L4 State Machine → Anti-Spoiler Guardrail.
5. `request_next_hint_level(session_id, problem_id="")` — Explicitly escalate hint level (`L1 → L2 → L3`).
6. `reveal_solution(session_id, problem_id="")` — Explicitly unlock `L4_SOLUTION`.

---

## Architecture & Development

```mermaid
flowchart LR
    subgraph Adapters["Thin Adapters"]
        UI["Streamlit Dual-Pane IDE<br/>app_streamlit.py"]
        CLI["Typer CLI<br/>cli.py"]
        MCP["FastMCP Server (stdio)<br/>mcp_server.py"]
    end

    subgraph Core["Headless Core"]
        AC["SocraticAgent<br/>L1-L4 State Machine + Pre-Code Chat"]
        SB["LocalSubprocessSandbox<br/>AST Whitelist + python -I"]
        GD["Anti-Spoiler Guardrail<br/>Regex + AST + Deterministic Fallback"]
        ADV["Adversarial Engine<br/>Anti-Greedy Counterexample Oracle"]
        IMP["Importers &amp; Fetcher<br/>LeetCode URL / MBPP / HumanEval"]
        ST["SessionStore &amp; ProblemBank<br/>Atomic JSON + Unified Diff"]
        SEC["EncryptedConfigStore<br/>DPAPI / PBKDF2 + Fernet"]
    end

    UI --> AC
    CLI --> AC
    MCP --> AC
    AC --> SB
    AC --> GD
    AC --> ADV
    AC --> IMP
    AC --> ST
    AC -.-> SEC
```

### Run Offline Test Suite

```powershell
# Runs all 33 deterministic tests (sandbox security, anti-spoiler guardrail,
# anti-greedy Hack oracle, MBPP/HumanEval/LeetCode importers, encrypted secrets, layering rules)
.\.venv\Scripts\python.exe -m pytest -v
```

### License

MIT License — see [LICENSE](LICENSE).
