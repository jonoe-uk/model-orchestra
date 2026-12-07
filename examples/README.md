# Examples

Copy any of these prompts into Claude Code after installing the plugin. Check
first with **"run providers_status"**: it is free and shows which providers are set up.

All data in this folder is made up.

## 1. Research with sources (Gemini + Google Search)

> What changed in the UK's IR35 off-payroll rules in the last 12 months? Use Gemini
> with Google Search and cite your sources.

Claude calls `gemini_ask` with `google_search: true` and gets an answer plus source
URLs, then checks it and writes the final reply itself.

## 2. A second opinion (OpenAI)

> Draft three pricing tiers for a small-business AI automation service, then have
> OpenAI critique them as a sceptical buyer. Revise based on anything valid.

Claude writes the draft, calls `openai_ask` for the critique and decides which points
to act on.

## 3. Check a high-stakes fact (`cross_check`)

> Before I put it on the website: is it true that Ollama models run fully offline
> after download? Cross-check across the models.

The same question goes to several models. If they disagree, Claude flags it to you
instead of picking one.

## 4. Bulk, private classification (`local_batch`)

> Classify every row in examples/enquiries.csv as lead, support or spam with
> local_batch. Give each a one-line reason. Escalate unsure ones to local:qwen3:32b.

Each CSV row is sent to your local model with a JSON schema such as:

```json
{
  "type": "object",
  "properties": {
    "label": {"enum": ["lead", "support", "spam"]},
    "reason": {"type": "string"}
  },
  "required": ["label", "reason"]
}
```

The server wraps your schema so every answer also carries a 0–1 confidence. Answers
below `min_confidence` (default 0.7) move to the next model in `escalate_to`.

You get back how many rows were done and by which model, a small spot-check
sample, any rows still needing Claude (with a best guess), and the path of a JSONL
file with every result. Ask Claude for counts per label and it reads them from that file.
Nothing leaves your machine unless you list a cloud model in `escalate_to`.

## 5. What did that cost? (`usage_report`)

> Show my usage_report for the last 7 days.

Calls, failures, tokens, estimated cost, latency and schema pass rate per model, and
today's spend against your caps. Prompts and answers are never logged.
