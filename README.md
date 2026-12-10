# model-orchestra

[![CI](https://github.com/jonoe-uk/model-orchestra/actions/workflows/ci.yml/badge.svg)](https://github.com/jonoe-uk/model-orchestra/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Let Claude use Gemini, OpenAI and a local Llama as tools, with spending caps,
checked output and private data kept on your machine.**

Multi-model orchestration where **Claude is the conductor** and Gemini, OpenAI and a
local Llama are instruments it plays when they are the better tool for the job.

```
                         ┌───────────────────────────────┐
             you ──────▶ │  Claude (orchestrator)        │  plans, codes, decides,
                         │  + model-router skill         │  checks everything
                         └──────────────┬────────────────┘
                                        │ MCP tools
     ┌──────────────┬─────────────┬───────┴──────┬──────────────┬──────────────┐
     ▼              ▼             ▼              ▼              ▼              ▼
 gemini_ask     openai_ask    local_ask     local_batch    cross_check   usage_report
 (Google        (2nd opinion) (Ollama, one  (many items,   (same Q to    (cost, pass
  Search)                      private job)  escalates      several)      rates, caps)
                                             weak answers)
     └──── every call: spending cap check → call → schema check/repair → usage log ────┘
```

## What's new in 0.2

| Feature | What it does | Why it matters |
|---|---|---|
| `local_batch` | Runs hundreds of items through one template + schema in parallel; writes full results to a JSONL file and returns only a summary, a spot-check sample and the items that need Claude | Claude's own tokens are the main cost of delegating; this cuts them by an order of magnitude on bulk jobs |
| Confidence escalation | Each batch answer is self-rated 0–1; invalid or low-confidence items move along `escalate_to` (e.g. bigger local model → Gemini); leftovers come back to Claude with a best guess | Most items stay cheap; only hard ones cost more. Default is no escalation, so private data stays local |
| `input_files` | Every ask tool takes file paths; the server reads them (project folder only, secrets files refused, size caps) | Claude no longer spends output tokens pasting documents into tool calls |
| Usage log + `usage_report` | Every call logged (tokens, estimated cost, latency, schema pass rate; never prompts or answers) | Shows with numbers which delegations pay off |
| Daily spending caps | `MAX_DAILY_USD`, `MAX_DAILY_USD_GEMINI`, `MAX_DAILY_USD_OPENAI`; enforced in code before each call | A hard stop, not just an instruction. Fails closed if a capped model has no price |
| Structured output everywhere | `json_schema` now works on Gemini and OpenAI too (native where supported, then validated and repaired once) | Same checked output from any provider; needed for escalation |

## Design choices

- **One model in charge.** Gemini, OpenAI and Llama are MCP tools, not peers. Claude
  briefs them, checks what comes back and owns the final answer.
- **Route by strength, not brand.** Gemini for live, Google-grounded facts; OpenAI
  for an independent critique; a local Llama for private and bulk work with a JSON
  schema; `cross_check` when a fact is high-stakes.
- **Gemini can't see your Gmail, Drive or Calendar** through its API. Claude's own
  connectors handle your accounts.
- **Private by default.** Nothing escalates to a cloud model unless you ask, and the
  routing skill tells Claude never to send secrets or client data there.
- **Limits in code, not just instructions.** Spending caps, file-access rules and
  schema checks are enforced by the server.

## What's in the box

```
.claude-plugin/marketplace.json      ← makes this repo an installable plugin marketplace
plugins/model-orchestra/
  .claude-plugin/plugin.json
  .mcp.json                          ← starts the MCP server automatically
  skills/model-router/SKILL.md       ← when to delegate, how to brief, how to check
  server/                            ← the MCP server (Python, MCP SDK 2.x)
    src/model_orchestra/
      server.py      tools + entry point
      providers.py   Gemini / OpenAI / Ollama clients and the single ask() call path
      batch.py       local_batch + escalation
      usage.py       usage log, prices, spending caps, report
      files.py       safe input_files reading
    tests/                           ← 41 tests, no network needed
    Dockerfile                       ← for remote/cloud deployment
managed-agents/                      ← optional cloud version on Claude Managed Agents
  orchestrator.md coder.md reviewer.md model-desk.md
examples/                            ← ready-to-paste prompts and sample data
```

## Option A: Claude Code plugin (recommended; includes local Llama)

Runs on your machine, so it can reach Ollama on `localhost`.

**1. Prerequisites**

```bash
# uv (runs the server and installs its dependencies)
curl -LsSf https://astral.sh/uv/install.sh | sh
# Ollama + a model, for local_ask
ollama pull llama3.1          # or any model; set LOCAL_MODEL to match `ollama list`
```

**2. API keys** (add to your shell profile; any provider can be left out)

```bash
export GEMINI_API_KEY=...       # https://aistudio.google.com/apikey
export OPENAI_API_KEY=...       # https://platform.openai.com/api-keys
# optional overrides — model names change often, so set these to current ones:
export GEMINI_MODEL=gemini-3.5-flash
export OPENAI_MODEL=gpt-6-astra
export LOCAL_MODEL=llama3.1
# strongly recommended: daily spending caps in USD (cloud providers only)
export MAX_DAILY_USD=5
export MAX_DAILY_USD_OPENAI=2
```

The first start takes a little longer while `uv` installs the server's dependencies.

**3. Install**

```
/plugin marketplace add jonoe-uk/model-orchestra
/plugin install model-orchestra@model-orchestra
```

Or from a local checkout: `/plugin marketplace add ./path/to/model-orchestra`.

**4. Check it:** ask Claude "run providers_status". Then try:
"What changed in UK freelance IR35 rules this year? Use Gemini with Google Search
and cite sources." or "Classify every row in enquiries.csv as lead, spam or support
with local_batch, escalating unsure ones to local:qwen3:32b." Later: "Show my usage_report."
More ready-to-paste prompts and sample data are in [`examples/`](examples/).

### Claude Desktop (without the plugin system)

Add to `claude_desktop_config.json`. Claude Desktop starts servers outside any project, so
`input_files` stays off until you set `MODEL_ORCHESTRA_ALLOWED_DIRS`:

```json
{
  "mcpServers": {
    "model-orchestra": {
      "command": "uv",
      "args": ["run", "--quiet", "--project", "/ABSOLUTE/PATH/plugins/model-orchestra/server", "model-orchestra"],
      "env": {
        "GEMINI_API_KEY": "...", "OPENAI_API_KEY": "...", "LOCAL_MODEL": "llama3.1",
        "MAX_DAILY_USD": "5",
        "MODEL_ORCHESTRA_ALLOWED_DIRS": "/ABSOLUTE/PATH/TO/YOUR/PROJECTS"
      }
    }
  }
}
```

The routing skill is `plugins/model-orchestra/skills/model-router/SKILL.md`. Zip
that folder and upload it as a skill in Claude if you want the same routing rules there.

## Option B: Claude Managed Agents (cloud)

This is the setup from the Managed Agents multiagent docs: an Opus orchestrator with
three predefined subagents. Only **model-desk** declares the MCP server, so it is the
only agent that can send data to non-Claude models.

| Agent | Model | Job |
|---|---|---|
| orchestrator | Opus 5.5 | Plans, delegates, starts workflow runs for many-piece jobs, answers you |
| coder | Sonnet 5.5 | Implements specs, runs tests |
| reviewer | Haiku 5.5 | Reviews against criteria; no web access |
| model-desk | Sonnet 5.5 | Briefs and checks Gemini / OpenAI / local Llama via MCP |

**1. Deploy the MCP server** somewhere with HTTPS (Cloud Run, Fly.io, Render...)
using `plugins/model-orchestra/server/Dockerfile`. Set `MCP_AUTH_TOKEN` (a long
random string), `GEMINI_API_KEY`, `OPENAI_API_KEY`. The server refuses to start on a
public interface without `MCP_AUTH_TOKEN`.

**2. Put the URL in** `managed-agents/model-desk.md` (`.../mcp`).

**3. Create the agents:**

```bash
cd managed-agents
ant apply orchestrator.md coder.md reviewer.md model-desk.md
```

**4. Create a vault** holding the bearer token for your server URL (see the
[vaults docs](https://platform.claude.com/docs/en/managed-agents/vaults)), then a
session with a **budget** (workflow runs fan out and every agent uses tokens):

```bash
ant beta:sessions create --agent "$ORCHESTRATOR_ID" \
  --environment-id "$ENVIRONMENT_ID" --vault-id "$VAULT_ID"
```

Notes:
- Local Llama isn't reachable from the cloud unless you expose your Ollama through a
  private tunnel and set `OLLAMA_HOST` on the server. Without it, model-desk reports
  the local model as unavailable rather than sending private data to the cloud.
- Delegation is one level deep, so subagents can't have their own `multiagent` block.
- If `ant apply` doesn't resolve file paths under `workflows.predefined_agents`,
  replace them with the agent IDs it printed for coder, reviewer and model-desk.
- Not available on Amazon Bedrock (`multiagent_20261001` isn't supported there).

## Status

Version 0.2.0, beta. All 41 tests pass with HTTP mocked. The plugin has not yet been
run against the live Gemini, OpenAI and Ollama APIs, so please
[open an issue](https://github.com/jonoe-uk/model-orchestra/issues) if something doesn't work with a real key.

## Roadmap

- Retries with backoff on 429/5xx, and a fallback from Gemini to OpenAI web search
- Response cache (SQLite, keyed on provider, model, prompt and schema, with a TTL)
- Golden-set evals per task type, to choose models and thresholds with numbers
- Secret and PII redaction enforced in code before any cloud call
- Treating Gemini's web-grounded output as untrusted data (prompt-injection hygiene)
- `models.yaml` aliases (fast / cheap / smart) and any OpenAI-compatible endpoint
  (LM Studio, vLLM, OpenRouter)
- PyPI release so the server runs with `uvx model-orchestra`

## Tools reference

All three ask tools also take `input_files` and `json_schema`; with a schema they
return `data`, `valid` and (if invalid) `validation_errors`. Every result has
`usage: {input_tokens, output_tokens, cost_usd, latency_s}`.

| Tool | Key arguments | Returns |
|---|---|---|
| `gemini_ask` | `prompt`, `system`, `google_search`, `model`, `max_output_tokens` | `text`, `sources[]`, `finish_reason` |
| `openai_ask` | `prompt`, `system`, `reasoning_effort`, `model`, `max_output_tokens` | `text`, `status`, `incomplete_reason` |
| `local_ask` | `prompt`, `system`, `model`, `max_output_tokens` | `text` |
| `local_batch` | `prompt_template` (with `{item}`), `json_schema`, `items` or `input_file`, `escalate_to[]`, `min_confidence`, `concurrency`, `output_path` | counts, `done_by_tier`, `needs_claude_items`, `spot_check_sample`, `cost_usd`, `output_file` |
| `cross_check` | `prompt`, `models[]`, `system`, `input_files`, `google_search` | `answers{model: result or error}` |
| `usage_report` | `days` | per-model calls, failures, tokens, cost, repairs, latency, schema pass rate; today's spend vs caps |
| `providers_status` | — | keys, models, prices known, Ollama models, allowed folders, caps |

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY`, `OPENAI_API_KEY` | — | Provider keys (each optional) |
| `GEMINI_MODEL`, `OPENAI_MODEL`, `LOCAL_MODEL` | `gemini-3.5-flash`, `gpt-6-astra`, `llama3.1` | Default models |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Ollama address |
| `MAX_DAILY_USD`, `MAX_DAILY_USD_GEMINI`, `MAX_DAILY_USD_OPENAI` | none | Daily caps (local calendar day) |
| `MODEL_ORCHESTRA_ALLOWED_DIRS` | the project folder | Folders `input_files` / `input_file` / `output_path` may use (`:`-separated) |
| `MODEL_ORCHESTRA_MAX_FILE_KB`, `MODEL_ORCHESTRA_MAX_TOTAL_KB` | 512, 2048 | File size limits |
| `MODEL_ORCHESTRA_HOME` | `~/.model-orchestra` | Usage log, `prices.json`, batch results |
| `MODEL_ORCHESTRA_TIMEOUT` | 180 | Seconds per request |
| `MCP_AUTH_TOKEN` | — | Required for HTTP mode on a public interface |

### Prices and caps

Built-in prices (USD per 1M tokens, standard tier, checked Dec 2026): Gemini 3.5
Flash $1.50 in / $9.00 out; GPT-6 Astra $10 in / $50 out. Add or override any model
in `~/.model-orchestra/prices.json`:

```json
{ "gpt-5.6-sol": {"input": 4, "output": 20}, "gemini-3.5-flash-lite": {"input": 0.3, "output": 2.5} }
```

Costs are estimates: long-context surcharges, cached-input discounts and Google
Search query fees aren't included (search query counts are logged). Caps are
checked before every request, so parallel requests already in flight can overshoot a
cap slightly. If a cap is set and a capped model has no price, calls are refused
rather than left uncounted.

### Confidence escalation: what to expect

Small local models are only roughly calibrated about their own confidence. Treat
`min_confidence` as a dial: check the spot-check sample, and raise the threshold if
wrong answers are getting through. The usage report's schema pass rate tells you
whether a model is up to the job at all.

## Development

```bash
cd plugins/model-orchestra/server
uv run --extra test pytest           # 41 tests, all HTTP mocked
uv run model-orchestra --transport http   # local HTTP on 127.0.0.1:8000/mcp
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the ground rules.

### Releasing

1. Bump `version` together in `server/pyproject.toml`, `__init__.py`,
   `plugin.json` and `marketplace.json` (CI fails if they differ), and move the
   "Unreleased" notes in `CHANGELOG.md` under the new version.
2. Tag the release (`git tag v0.x.y`) and push the tag. The repo itself is the
   plugin marketplace, so users get the new version on their next update.
3. Optional: publish the server to PyPI (`uv build && uv publish` in `server/`).

## Security

Report vulnerabilities privately: see [SECURITY.md](SECURITY.md).

- Calls to Gemini/OpenAI send your prompt to those companies under their terms.
  The skill tells Claude not to send secrets or client-confidential data there.
- OpenAI calls are made with `store: false`.
- Remote mode requires a bearer token; keep it in a secret manager, not in git.
- Keys are read from the environment only and never returned by any tool.
- `input_files` only reads inside allowed folders and refuses `.env`, keys, `.ssh`,
  credentials and similar files. On a remote server file access is off by default.
- The usage log holds metadata only: no prompts, files or answers.

## License

MIT
