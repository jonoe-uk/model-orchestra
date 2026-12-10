# Changelog

All notable changes are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

- Open-source release prep: CI, contributing and security guides, examples.
- Fix: local calls now also state the JSON schema in the prompt. Some Ollama runners
  ignore `format`, which made small models return the wrong shape and escalate every item.

## 0.2.0

- `local_batch`: runs many items through one prompt template and JSON schema in
  parallel, writes full results to a JSONL file and returns only a summary,
  a spot-check sample and the items that need Claude.
- Confidence escalation: invalid or low-confidence batch answers move along
  `escalate_to` (for example a bigger local model, then Gemini). Off by default.
- `input_files` on every ask tool: the server reads files itself (allowed folders
  only, secrets files refused, size caps).
- Usage log and `usage_report`: tokens, estimated cost, latency and schema pass rate
  per model. Never prompts or answers.
- Daily spending caps (`MAX_DAILY_USD`, `MAX_DAILY_USD_GEMINI`,
  `MAX_DAILY_USD_OPENAI`), enforced in code and failing closed.
- `json_schema` structured output on Gemini and OpenAI as well as Ollama,
  validated and repaired once.
- Bearer-token HTTP mode and a Dockerfile for remote deployment.

## 0.1.0

- First version: `gemini_ask` (Google Search grounding), `openai_ask`,
  `local_ask` (Ollama), `cross_check` and `providers_status`, plus the
  `model-router` skill.
