"""local_batch: run many small, schema-checked jobs and return only a summary.

Every item is answered as {"answer": <your schema>, "confidence": 0..1}.
Items that fail validation or come back below `min_confidence` move to the next
tier in the escalation chain (e.g. a bigger local model, then Gemini). Whatever
is still unresolved after the last tier is handed back to Claude.

Full results go to a JSONL file; Claude gets counts, cost, a few samples to
spot-check, and the items that need its attention.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import random
from datetime import datetime
from pathlib import Path
from typing import Any

from . import files, providers, usage
from .providers import ProviderError
from .usage import BudgetExceeded

MAX_ITEMS = 5000
CONFIDENCE_NOTE = (
    "\n\nAnswer as JSON: {\"answer\": <the answer>, \"confidence\": <0 to 1>}. "
    "confidence is the probability that your answer is correct. Use a value below 0.7 "
    "when the input is ambiguous, information is missing, or you are guessing."
)


def wrap_schema(schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "answer": schema,
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["answer", "confidence"],
        "additionalProperties": False,
    }


def load_items(items: list[str] | None, input_file: str | None) -> list[str]:
    if bool(items) == bool(input_file):
        raise ProviderError("Give exactly one of `items` or `input_file`.")
    if items:
        loaded = [str(i) for i in items]
    else:
        path, text = files.read_text(input_file)  # type: ignore[arg-type]
        suffix = path.suffix.lower()
        if suffix == ".jsonl":
            loaded = []
            for n, line in enumerate(text.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    value = json.loads(line)
                except ValueError as exc:
                    raise ProviderError(f"{path.name} line {n} is not valid JSON") from exc
                loaded.append(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        elif suffix == ".csv":
            loaded = [json.dumps(row, ensure_ascii=False) for row in csv.DictReader(io.StringIO(text))]
        else:
            loaded = [line for line in text.splitlines() if line.strip()]
    if not loaded:
        raise ProviderError("No items to process.")
    if len(loaded) > MAX_ITEMS:
        raise ProviderError(f"{len(loaded)} items is over the {MAX_ITEMS} limit; split the batch.")
    return loaded


def _output_path(output_path: str | None) -> Path:
    if output_path:
        path = files.resolve(output_path, must_exist=False)
        if not path.parent.is_dir():
            raise ProviderError(f"Folder does not exist: {path.parent}")
        return path
    folder = usage.home() / "batches"
    folder.mkdir(exist_ok=True)
    return folder / f"batch-{datetime.now().strftime('%Y%m%d-%H%M%S')}.jsonl"


async def run_batch(
    *,
    prompt_template: str,
    json_schema: dict[str, Any],
    items: list[str] | None = None,
    input_file: str | None = None,
    system: str | None = None,
    model: str | None = None,
    escalate_to: list[str] | None = None,
    min_confidence: float = 0.7,
    concurrency: int = 4,
    output_path: str | None = None,
    max_output_tokens: int = 1024,
) -> dict[str, Any]:
    if "{item}" not in prompt_template:
        raise ProviderError("prompt_template must contain {item}, where each item is inserted.")
    providers.check_schema(json_schema)
    data = load_items(items, input_file)
    out_path = _output_path(output_path)
    tiers = [("local", model or providers.local_model())] + [providers.parse_target(t) for t in escalate_to or []]
    schema = wrap_schema(json_schema)
    started = usage.now_ms()

    records: list[dict[str, Any]] = [
        {"index": i, "item": item, "status": "pending", "tried": []} for i, item in enumerate(data)
    ]
    per_tier: dict[str, int] = {}
    total_cost = 0.0
    cost_known = True
    sem = asyncio.Semaphore(max(1, min(concurrency, 32)))

    async with providers.make_client() as client:
        for provider, tier_model in tiers:
            tier = f"{provider}:{tier_model}"
            pending = [r for r in records if r["status"] == "pending"]
            if not pending:
                break
            stopped: list[str] = []  # budget hit -> skip rest of this tier

            async def work(rec: dict[str, Any]) -> None:
                nonlocal total_cost, cost_known
                async with sem:
                    if stopped:
                        rec["tried"].append({"tier": tier, "skipped": stopped[0]})
                        return
                    prompt = prompt_template.replace("{item}", rec["item"]) + CONFIDENCE_NOTE
                    try:
                        res = await providers.ask(provider, client, prompt, system=system, model=tier_model,
                                                  json_schema=schema, max_output_tokens=max_output_tokens,
                                                  tool="local_batch")
                    except BudgetExceeded as exc:
                        stopped.append(str(exc))
                        rec["tried"].append({"tier": tier, "skipped": str(exc)})
                        return
                    except ProviderError as exc:
                        rec["tried"].append({"tier": tier, "error": str(exc)[:300]})
                        return
                    spent = res["usage"]["cost_usd"]
                    if spent is None:
                        cost_known = False
                    else:
                        total_cost += spent
                    if not res.get("valid"):
                        rec["tried"].append({"tier": tier, "invalid": res.get("validation_errors")})
                        return
                    conf = float(res["data"]["confidence"])
                    rec["tried"].append({"tier": tier, "confidence": conf})
                    if conf >= min_confidence:
                        rec.update(status="done", answer=res["data"]["answer"], confidence=conf, model=tier)
                        per_tier[tier] = per_tier.get(tier, 0) + 1
                    else:
                        # keep the best low-confidence answer as a hint for Claude
                        if conf > rec.get("best_confidence", -1):
                            rec.update(best_answer=res["data"]["answer"], best_confidence=conf, best_model=tier)

            await asyncio.gather(*(work(r) for r in pending))

    for rec in records:
        if rec["status"] == "pending":
            rec["status"] = "needs_claude"
            last = rec["tried"][-1] if rec["tried"] else {}
            if "confidence" in last:
                rec["reason"] = f"low confidence ({rec.get('best_confidence', last['confidence']):.2f})"
            elif "invalid" in last:
                rec["reason"] = "output failed the schema"
            elif "skipped" in last:
                rec["reason"] = "spending cap reached"
            else:
                rec["reason"] = last.get("error", "no answer")

    with out_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    done = [r for r in records if r["status"] == "done"]
    needs = [r for r in records if r["status"] == "needs_claude"]
    sample = random.Random(len(records)).sample(done, min(5, len(done)))
    reasons: dict[str, int] = {}
    for r in needs:
        key = r["reason"].split(" (")[0]
        reasons[key] = reasons.get(key, 0) + 1

    return {
        "total": len(records),
        "done": len(done),
        "needs_claude": len(needs),
        "done_by_tier": per_tier,
        "needs_claude_reasons": reasons,
        "needs_claude_items": [
            {"index": r["index"], "item": _clip(r["item"], 300), "reason": r["reason"],
             **({"best_guess": r["best_answer"]} if "best_answer" in r else {})}
            for r in needs[:20]
        ],
        "more_needs_claude_in_file": max(0, len(needs) - 20),
        "spot_check_sample": [
            {"index": r["index"], "item": _clip(r["item"], 200), "answer": r["answer"],
             "confidence": r["confidence"], "model": r["model"]}
            for r in sample
        ],
        "cost_usd": round(total_cost, 4) if cost_known else None,
        "elapsed_s": round((usage.now_ms() - started) / 1000, 1),
        "output_file": str(out_path),
        "tiers": [f"{p}:{m}" for p, m in tiers],
    }


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"
