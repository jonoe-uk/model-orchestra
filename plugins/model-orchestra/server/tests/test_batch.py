import json

import httpx
import pytest

from conftest import call, gemini_reply, log_entries, mock_client, ollama_reply

SCHEMA = {"type": "string", "enum": ["lead", "spam", "support"]}
TEMPLATE = "Classify this enquiry as lead, spam or support:\n{item}"


def answer(label, conf):
    return json.dumps({"answer": label, "confidence": conf})


def router(local_rules, gemini_rules=None, local_bad=()):
    """Mock that answers by looking for item text in the prompt."""
    def handler(req):
        body = json.loads(req.content)
        if "generateContent" in req.url.path:
            prompt = body["contents"][0]["parts"][0]["text"]
            for key, reply in (gemini_rules or {}).items():
                if key in prompt:
                    return gemini_reply(reply)
            return gemini_reply(answer("support", 0.4))
        prompt = body["messages"][-1]["content"]
        for key in local_bad:
            if key in prompt:
                return ollama_reply("garbage")
        for key, reply in local_rules.items():
            if key in prompt:
                return ollama_reply(reply)
        return ollama_reply(answer("spam", 0.95))
    return handler


async def test_batch_escalates_and_summarises(monkeypatch, isolated):
    mock_client(monkeypatch, router(
        local_rules={"buy now": answer("spam", 0.99), "quote for": answer("lead", 0.9),
                     "maybe": answer("lead", 0.5), "unclear": answer("support", 0.3)},
        gemini_rules={"maybe": answer("lead", 0.92)},
        local_bad=("broken",),
    ))
    items = ["buy now cheap", "quote for website", "maybe interested", "unclear thing", "broken input"]
    out = await call("local_batch", prompt_template=TEMPLATE, json_schema=SCHEMA, items=items,
                     escalate_to=["gemini"], output_path="results.jsonl")

    assert out["total"] == 5 and out["done"] == 3 and out["needs_claude"] == 2
    assert out["done_by_tier"] == {"local:llama3.1": 2, "gemini:gemini-3.5-flash": 1}
    reasons = {i["item"]: i["reason"] for i in out["needs_claude_items"]}
    assert reasons["unclear thing"].startswith("low confidence")
    assert out["tiers"] == ["local:llama3.1", "gemini:gemini-3.5-flash"]
    assert out["cost_usd"] > 0 and len(out["spot_check_sample"]) == 3

    lines = [json.loads(l) for l in (isolated / "results.jsonl").read_text().splitlines()]
    assert [l["index"] for l in lines] == [0, 1, 2, 3, 4]
    assert lines[2]["answer"] == "lead" and lines[2]["model"].startswith("gemini")
    assert [t["tier"] for t in lines[2]["tried"]] == ["local:llama3.1", "gemini:gemini-3.5-flash"]
    # every call was logged under the batch tool
    assert {e["tool"] for e in log_entries()} == {"local_batch"}


async def test_no_escalation_by_default_keeps_data_local(monkeypatch):
    calls = mock_client(monkeypatch, router(local_rules={"x": answer("lead", 0.2)}))
    out = await call("local_batch", prompt_template=TEMPLATE, json_schema=SCHEMA, items=["x"])
    assert out["needs_claude"] == 1
    assert out["needs_claude_items"][0]["best_guess"] == "lead"
    assert all("generateContent" not in str(c.url) for c in calls)


async def test_escalation_to_bigger_local_model(monkeypatch):
    models = []

    def handler(req):
        body = json.loads(req.content)
        models.append(body["model"])
        return ollama_reply(answer("lead", 0.5 if body["model"] == "llama3.1" else 0.9))

    mock_client(monkeypatch, handler)
    out = await call("local_batch", prompt_template=TEMPLATE, json_schema=SCHEMA, items=["a", "b"],
                     escalate_to=["local:qwen3:32b"])
    assert out["done_by_tier"] == {"local:qwen3:32b": 2}
    assert sorted(models) == ["llama3.1", "llama3.1", "qwen3:32b", "qwen3:32b"]


async def test_spending_cap_stops_cloud_tier(monkeypatch):
    monkeypatch.setenv("MAX_DAILY_USD_GEMINI", "0.000001")
    mock_client(monkeypatch, router(local_rules={"": answer("lead", 0.1)},
                                    gemini_rules={"": answer("lead", 0.99)}))
    out = await call("local_batch", prompt_template=TEMPLATE, json_schema=SCHEMA,
                     items=[f"item {i}" for i in range(6)], escalate_to=["gemini"], concurrency=1)
    # the first Gemini call spends past the tiny cap; the rest are skipped, not sent
    assert out["done"] == 1
    assert out["needs_claude_reasons"] == {"spending cap reached": 5}


async def test_input_file_formats(monkeypatch, isolated):
    (isolated / "in.csv").write_text("name,msg\nAnn,hello\nBob,buy now\n")
    (isolated / "in.jsonl").write_text('"plain"\n{"k": 1}\n\n')
    seen = []

    def handler(req):
        seen.append(json.loads(req.content)["messages"][-1]["content"])
        return ollama_reply(answer("lead", 0.9))

    mock_client(monkeypatch, handler)
    out = await call("local_batch", prompt_template="{item}", json_schema=SCHEMA, input_file="in.csv")
    assert out["total"] == 2
    assert any('{"name": "Ann", "msg": "hello"}' in s for s in seen)
    out = await call("local_batch", prompt_template="{item}", json_schema=SCHEMA, input_file="in.jsonl")
    assert out["total"] == 2


async def test_batch_input_validation(monkeypatch):
    mock_client(monkeypatch, lambda req: ollama_reply("x"))
    with pytest.raises(Exception, match="must contain \\{item\\}"):
        await call("local_batch", prompt_template="no slot", json_schema=SCHEMA, items=["a"])
    with pytest.raises(Exception, match="exactly one of"):
        await call("local_batch", prompt_template="{item}", json_schema=SCHEMA)
    with pytest.raises(Exception, match="Unknown provider"):
        await call("local_batch", prompt_template="{item}", json_schema=SCHEMA, items=["a"],
                   escalate_to=["claude"])


async def test_default_output_goes_to_home(monkeypatch):
    mock_client(monkeypatch, lambda req: ollama_reply(answer("spam", 0.9)))
    out = await call("local_batch", prompt_template="{item}", json_schema=SCHEMA, items=["a"])
    assert "/batches/batch-" in out["output_file"]
