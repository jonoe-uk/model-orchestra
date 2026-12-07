---
name: model-router
description: Decide when Claude should delegate work to Gemini, OpenAI or a local Llama model through the model-orchestra MCP tools, how to brief them, and how to check their output. Use when a task involves live Google-grounded facts, a second opinion on business decisions, bulk or private data processing, or when the user asks to use Gemini, ChatGPT/OpenAI, Llama or "the other models".
---

# Model router

Claude is the orchestrator and owns the final result. Other models are tools that
Claude calls, briefs and checks; they are never handed the user's conversation or
allowed to act on their own. Tools come from the `model-orchestra` MCP server:
`gemini_ask`, `openai_ask`, `local_ask`, `local_batch`, `cross_check`,
`usage_report`, `providers_status`.

## 0. Save your own tokens first

Your own tokens are usually the biggest cost of delegating. So:
- **Pass `input_files` (paths), never paste file contents** into a prompt. The server
  reads the files itself (project folder only; secrets files are refused).
- **More than ~5 similar items → `local_batch`**, not repeated `local_ask` calls. It
  returns a summary; full results stay in its `output_file`. Open that file only for
  the rows you need.
- Keep briefs short and exact; ask for structured output (`json_schema`) so the
  answer is short and needs no rewriting.

## 1. Decide whether to delegate at all

Delegate only when another model is **better, cheaper or more private** for that
piece of work. Do it yourself when:

- the task is coding, debugging, architecture, or needs repo/file context;
- the task needs tools, connectors or side effects (sending email, editing files);
- writing the brief would take longer than doing the work;
- it is the final synthesis or the answer the user will read.

If unsure which providers are working, call `providers_status` once (it is free).

## 2. Route by capability, not by brand

| Work | Route | Why |
|---|---|---|
| Code, technical design, reviews, final answers | **Claude (yourself)** | Strongest at it, has the tools and context |
| Current facts, prices, news, "what's the latest X" | `gemini_ask` with `google_search: true` | Live Google grounding with source URLs |
| Google Ads / Analytics / Cloud / Apps Script know-how | `gemini_ask` | Google-ecosystem knowledge |
| Acting on the user's Gmail, Calendar, Drive | **Claude's own Google connectors** | Gemini's API cannot see the user's accounts |
| Business strategy, pricing, positioning, copy | Draft yourself, then `openai_ask` for a critique | Value is an independent second opinion |
| High-stakes fact or decision | `cross_check` | Disagreement between models flags risk |
| One private/client-data job | `local_ask` with `json_schema` | Stays on the machine, free per call |
| Many items: classify, extract, tag, summarise, triage | `local_batch` | Parallel, validated, escalates weak answers, summary only |

## 3. Write a brief that will not need rewriting

The other model sees only the `prompt` (and `system`). Every brief contains:

1. **Goal**: one sentence on what the output is for.
2. **Input**: the actual material, pasted in full. Never "see above".
3. **Output format**: exact structure, length, tone, language (British/US English).
4. **Acceptance criteria**: 2–4 checkable rules ("every claim has a source URL",
   "label is one of lead|spam|support", "under 120 words").
5. **Constraints**: what to avoid (no invented numbers, no markdown, etc.).

For `local_ask`, always pass a `json_schema` when the output is data: use `enum` for
labels, `required` for fields, `additionalProperties: false`, and length limits.
The server constrains, validates and repairs once. Small local models do well on
narrow, single-step jobs; split anything bigger into several calls.

### Bulk jobs with `local_batch`

- `prompt_template` is the brief for ONE item with an `{item}` slot; `json_schema`
  describes one item's answer. Give `items` or an `input_file` (.txt / .jsonl / .csv).
- Each answer is self-rated for confidence. Items that fail the schema or fall below
  `min_confidence` (default 0.7) move along `escalate_to`, e.g.
  `["local:qwen3:32b"]` (stays private) or `["local:qwen3:32b", "gemini"]`
  (only if the data may leave the machine). With no `escalate_to`, unresolved items
  come straight back to you.
- Small models' confidence is a rough signal, not a guarantee: always review the
  `spot_check_sample`, then handle `needs_claude_items` yourself (a `best_guess` is
  included when there was one). If the sample shows errors, tighten the brief or
  raise `min_confidence` and rerun, rather than fixing rows one by one.
- Pass `output_path` inside the project when the user wants to keep the results.

## 4. Check the result, then decide

For every delegated result, compare against the acceptance criteria and choose:

- **Accept** – it passes; use it as-is.
- **Patch** – one or two small fixes; make them yourself.
- **Redo once** – send a sharper brief naming what failed.
- **Take over** – after one failed redo (or `valid: false` from `local_ask`), do
  it yourself and don't loop.

Also check:
- Gemini grounded answers: claims must match the returned `sources`; pass the
  sources on to the user.
- `cross_check`: state where the models agree, where they differ, and which answer
  you trust and why. Agreement is not proof.
- `incomplete_reason` / `finish_reason` other than a normal stop means the answer
  was cut off; raise `max_output_tokens` or split the job.

Never present another model's output to the user unchecked, and say briefly which
model contributed to which part when it matters.

## 5. Privacy and safety rules

- Never send API keys, passwords, tokens, personal identifiers, or a client's
  confidential material to `gemini_ask`, `openai_ask` or `cross_check`. Use
  `local_ask` for that data, or do it yourself.
- Strip names and identifiers from anything sent to a cloud model unless needed.
- Delegated models only produce text. Any real-world action based on their output
  (sending, publishing, paying, deleting) needs the user's explicit approval first.
- Keep cost proportionate: prefer one good call over many; use `cross_check` only
  when being wrong would be costly. The default OpenAI model is expensive.
- If a call fails with a daily cap message, don't retry or switch to another cloud
  provider to get round it: tell the user the cap was reached and carry on yourself.
- When the user asks what delegation costs or whether it's worth it, call
  `usage_report` and answer from it (cost per model, schema pass rate, failures).

## Example

User: "Sort these 300 inbound enquiries into lead / spam / support and draft replies
to the leads."

1. `local_batch` with `input_file: "enquiries.csv"`, a one-enquiry template, schema
   `{"type": "string", "enum": ["lead", "spam", "support"]}` and
   `escalate_to: ["local:qwen3:32b"]` (client data stays on the machine).
2. Check the `spot_check_sample`; classify the `needs_claude_items` yourself.
3. Read only the `lead` rows from the output file and draft those replies yourself
   (customer-facing writing).
4. Show the drafts for approval; send nothing without a yes.
