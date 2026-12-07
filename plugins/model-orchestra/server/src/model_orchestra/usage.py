"""Usage log, prices and daily spending caps.

Every model call is appended as one JSON line to
$MODEL_ORCHESTRA_HOME/usage.jsonl (default ~/.model-orchestra/usage.jsonl).
Prompts and answers are NOT logged: only provider, model, tokens, cost,
latency and outcome.

Spending caps (USD per local calendar day, cloud providers only):
    MAX_DAILY_USD           all cloud providers together
    MAX_DAILY_USD_GEMINI    Gemini only
    MAX_DAILY_USD_OPENAI    OpenAI only
"""

from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# USD per 1M tokens (standard tier, short context). Override or extend in
# $MODEL_ORCHESTRA_HOME/prices.json, e.g. {"gpt-6-astra": {"input": 10, "output": 50}}.
# Verify against the providers' pricing pages; these were checked Dec 2026.
DEFAULT_PRICES: dict[str, dict[str, float]] = {
    "gemini-3.5-flash": {"input": 1.50, "output": 9.00},
    "gpt-6-astra": {"input": 10.00, "output": 50.00},
}

CLOUD = ("gemini", "openai")


class BudgetExceeded(RuntimeError):
    """Raised when a call would break a daily spending cap."""


def home() -> Path:
    path = Path(os.environ.get("MODEL_ORCHESTRA_HOME") or Path.home() / ".model-orchestra")
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_path() -> Path:
    return home() / "usage.jsonl"


# --------------------------------------------------------------------------- #
# Prices
# --------------------------------------------------------------------------- #
def prices() -> dict[str, dict[str, float]]:
    table = dict(DEFAULT_PRICES)
    custom = home() / "prices.json"
    if custom.exists():
        try:
            table.update(json.loads(custom.read_text()))
        except (ValueError, OSError):
            pass
    return table


def price_for(provider: str, model: str) -> dict[str, float] | None:
    if provider == "local":
        return {"input": 0.0, "output": 0.0}
    table = prices()
    if model in table:
        return table[model]
    # longest prefix match, e.g. "gemini-3.5-flash-001" -> "gemini-3.5-flash"
    matches = [k for k in table if model.startswith(k)]
    return table[max(matches, key=len)] if matches else None


def cost(provider: str, model: str, input_tokens: int | None, output_tokens: int | None) -> float | None:
    price = price_for(provider, model)
    if price is None:
        return None
    return round(((input_tokens or 0) * price["input"] + (output_tokens or 0) * price["output"]) / 1_000_000, 6)


# --------------------------------------------------------------------------- #
# Log + running daily totals (incremental tail-read, so other server
# processes writing the same log are counted too)
# --------------------------------------------------------------------------- #
class _Ledger:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.path: Path | None = None
        self.offset = 0
        self.daily: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))

    def _sync(self) -> None:
        path = log_path()
        if path != self.path:
            self.reset()
            self.path = path
        if not path.exists():
            return
        size = path.stat().st_size
        if size < self.offset:  # file was truncated/rotated
            self.reset()
            self.path = path
        if size == self.offset:
            return
        with path.open("rb") as fh:
            fh.seek(self.offset)
            chunk = fh.read()
        end = chunk.rfind(b"\n") + 1  # only complete lines
        for line in chunk[:end].splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("cost_usd"):
                self.daily[entry["ts"][:10]][entry["provider"]] += entry["cost_usd"]
        self.offset += end

    def spent_today(self, provider: str | None = None) -> float:
        self._sync()
        today = self.daily.get(_today(), {})
        if provider is None:
            return sum(v for k, v in today.items() if k in CLOUD)
        return today.get(provider, 0.0)


_ledger = _Ledger()


def _today() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def record(entry: dict[str, Any]) -> None:
    """Append one call to the log. Never raises: logging must not break a call."""
    entry = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), **entry}
    try:
        with log_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def _cap(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def caps() -> dict[str, float | None]:
    return {
        "all_cloud": _cap("MAX_DAILY_USD"),
        "gemini": _cap("MAX_DAILY_USD_GEMINI"),
        "openai": _cap("MAX_DAILY_USD_OPENAI"),
    }


def check_budget(provider: str, model: str) -> None:
    """Refuse a cloud call when today's spend has reached a cap."""
    if provider not in CLOUD:
        return
    limits = caps()
    own, overall = limits.get(provider), limits["all_cloud"]
    if own is None and overall is None:
        return
    if price_for(provider, model) is None:
        raise BudgetExceeded(
            f"A daily spending cap is set but there is no price for model '{model}', so spend "
            f"can't be tracked. Add it to {home() / 'prices.json'} as "
            f'{{"{model}": {{"input": <USD per 1M>, "output": <USD per 1M>}}}}.'
        )
    if own is not None and _ledger.spent_today(provider) >= own:
        raise BudgetExceeded(
            f"Daily {provider} cap of ${own:.2f} reached (spent ${_ledger.spent_today(provider):.2f} today)."
        )
    if overall is not None and _ledger.spent_today() >= overall:
        raise BudgetExceeded(
            f"Daily cloud cap of ${overall:.2f} reached (spent ${_ledger.spent_today():.2f} today)."
        )


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def report(days: int = 7) -> dict[str, Any]:
    since = datetime.now().astimezone() - timedelta(days=days)
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    by_tool: dict[str, int] = defaultdict(int)
    total_cost = 0.0
    unpriced = 0
    path = log_path()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
                if datetime.fromisoformat(e["ts"]) < since:
                    continue
            except (ValueError, KeyError):
                continue
            g = groups.setdefault(
                (e["provider"], e.get("model", "?")),
                {"calls": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                 "latency_ms_total": 0, "schema_calls": 0, "schema_valid": 0, "repairs": 0},
            )
            g["calls"] += 1
            g["failed"] += 0 if e.get("ok") else 1
            g["input_tokens"] += e.get("input_tokens") or 0
            g["output_tokens"] += e.get("output_tokens") or 0
            g["latency_ms_total"] += e.get("latency_ms") or 0
            g["repairs"] += max(0, (e.get("attempts") or 1) - 1)
            if e.get("valid") is not None:
                g["schema_calls"] += 1
                g["schema_valid"] += 1 if e["valid"] else 0
            if e.get("cost_usd") is not None:
                g["cost_usd"] += e["cost_usd"]
                total_cost += e["cost_usd"]
            elif e["provider"] in CLOUD and e.get("ok"):
                unpriced += 1
            by_tool[e.get("tool", "?")] += 1

    rows = []
    for (provider, model), g in sorted(groups.items()):
        calls = g.pop("calls")
        latency = g.pop("latency_ms_total")
        schema_calls, schema_valid = g.pop("schema_calls"), g.pop("schema_valid")
        rows.append({
            "provider": provider, "model": model, "calls": calls, **g,
            "cost_usd": round(g["cost_usd"], 4),
            "avg_latency_s": round(latency / calls / 1000, 2) if calls else None,
            "schema_pass_rate": round(schema_valid / schema_calls, 3) if schema_calls else None,
        })

    return {
        "period_days": days,
        "by_model": rows,
        "calls_by_tool": dict(by_tool),
        "total_cost_usd": round(total_cost, 4),
        "unpriced_cloud_calls": unpriced,
        "today": {
            "spent_usd": {p: round(_ledger.spent_today(p), 4) for p in CLOUD},
            "caps_usd": caps(),
        },
        "log_file": str(path),
        "prices_file": str(home() / "prices.json"),
    }


def now_ms() -> float:
    return time.monotonic() * 1000
