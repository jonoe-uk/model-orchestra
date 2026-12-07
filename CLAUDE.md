# model-orchestra: notes for Claude

## What this is
A Claude Code plugin + MCP server where Claude is the single orchestrator and other
models are tools: Gemini (Google Search grounding), OpenAI (second opinion), and a
local Llama via Ollama (private/bulk work). Repo root is a plugin marketplace; the
plugin is `plugins/model-orchestra/`. `managed-agents/` holds an optional cloud
setup for Claude Managed Agents (`ant apply`).

## Layout
- `plugins/model-orchestra/server/src/model_orchestra/`
  - `server.py` – MCP tools (MCP Python SDK **2.x**: `MCPServer`, not FastMCP) + stdio/HTTP entry point
  - `providers.py` – raw Gemini / OpenAI Responses / Ollama calls and the single `ask()` path:
    budget check → call → JSON-schema validate + 1 repair → usage log
  - `batch.py` – `local_batch` with confidence escalation across tiers
  - `usage.py` – JSONL usage log (no prompts), price table, daily USD caps, report
  - `files.py` – safe `input_files` reading (allowed dirs, secrets deny-list, size caps)
- `plugins/model-orchestra/skills/model-router/SKILL.md` – routing policy for Claude
- `plugins/model-orchestra/.mcp.json` – launches server with `uv run --project` (keeps the user's cwd)

## Commands
```bash
cd plugins/model-orchestra/server
uv run --extra test pytest -q          # 40 tests, HTTP fully mocked
uv run model-orchestra                 # stdio server
claude plugin validate . && claude plugin validate plugins/model-orchestra   # from repo root
```

## Conventions / decisions
- Every provider call goes through `providers.ask()` so caps, validation and logging apply.
- Tests mock HTTP via `providers.make_client` (see `tests/conftest.py`); no network in tests.
- Never log prompts or answers. Never send secrets to cloud providers. Escalation to cloud
  is opt-in (`escalate_to`), default keeps data local.
- Caps fail closed when a capped model has no price.
- Keep versions in sync: `pyproject.toml`, `__init__.py`, `plugin.json`, `marketplace.json`.
- Model names/prices change often: defaults live in `providers.DEFAULT_MODELS` and
  `usage.DEFAULT_PRICES` (Gemini 3.5 Flash $1.50/$9, GPT-6 Astra $10/$50 per 1M, checked Dec 2026).

## Status (v0.2.0)
Done: 7 tools (gemini_ask, openai_ask, local_ask, local_batch, cross_check, usage_report,
providers_status), input_files, usage log, spending caps, confidence escalation,
structured output on all providers, bearer-token HTTP mode, Dockerfile.
Not yet tested against the real Gemini/OpenAI/Ollama APIs.

Repo: `jonoe-uk/model-orchestra` (private for now; the open-source core is prepared:
CI in `.github/workflows/ci.yml`, CONTRIBUTING, SECURITY, CHANGELOG, `examples/`).
Still to do before making it public: test against the real Gemini/OpenAI/Ollama APIs.
Paid extras are planned separately and do not belong in this repo.

## Backlog (agreed ideas, not built)
- Response cache (sqlite, keyed on provider+model+prompt+schema, TTL)
- Golden-set evals per task type to choose models/thresholds with numbers
- Retries with backoff on 429/5xx; fallback Gemini → OpenAI web search
- Secret/PII redaction enforced in code before cloud calls
- Treat Gemini web-grounded output as untrusted data (prompt-injection hygiene)
- `models.yaml` aliases (fast/cheap/smart) + any OpenAI-compatible endpoint (LM Studio, vLLM, OpenRouter)
- PyPI release (`uvx model-orchestra`), GitHub Actions CI, examples/
- Managed Agents: Sonnet orchestrator + Opus advisor; model-desk on Haiku; always set a session budget
