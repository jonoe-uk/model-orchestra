import json
from datetime import datetime

import httpx
import pytest

from model_orchestra import files, usage

from conftest import call, gemini_reply, log_entries, mock_client


# ------------------------------- usage log --------------------------------- #
async def test_calls_are_logged_with_cost_but_no_prompt(monkeypatch):
    mock_client(monkeypatch, lambda req: gemini_reply("ok", prompt_tokens=1_000_000, out_tokens=100_000))
    out = await call("gemini_ask", prompt="TOP SECRET PROMPT")
    assert out["usage"]["cost_usd"] == pytest.approx(1.50 + 0.90)
    [entry] = log_entries()
    assert entry["provider"] == "gemini" and entry["ok"] is True
    assert entry["cost_usd"] == pytest.approx(2.40)
    assert "TOP SECRET" not in json.dumps(entry)


async def test_failures_are_logged(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(500, text="boom"))
    with pytest.raises(Exception):
        await call("openai_ask", prompt="x")
    [entry] = log_entries()
    assert entry["ok"] is False and "HTTP 500" in entry["error"]


async def test_usage_report_aggregates(monkeypatch):
    replies = iter(['{"a": 1}', "nope", "still nope"])

    def handler(req):
        if "generateContent" in req.url.path:
            return gemini_reply("hi", 2_000_000, 0)
        return httpx.Response(200, json={"message": {"content": next(replies)}})

    mock_client(monkeypatch, handler)
    await call("gemini_ask", prompt="x")
    schema = {"type": "object", "required": ["a"]}
    await call("local_ask", prompt="x", json_schema=schema)
    await call("local_ask", prompt="x", json_schema=schema)
    report = await call("usage_report", days=1)
    rows = {r["provider"]: r for r in report["by_model"]}
    assert rows["gemini"]["cost_usd"] == pytest.approx(3.0)
    assert rows["local"]["calls"] == 2 and rows["local"]["schema_pass_rate"] == 0.5
    assert rows["local"]["repairs"] == 1
    assert report["total_cost_usd"] == pytest.approx(3.0)
    assert report["calls_by_tool"] == {"gemini_ask": 1, "local_ask": 2}
    assert report["today"]["spent_usd"]["gemini"] == pytest.approx(3.0)


# ---------------------------- spending caps -------------------------------- #
def _seed_spend(provider, amount):
    usage.record({"tool": "seed", "provider": provider, "model": "x", "ok": True, "cost_usd": amount})


async def test_cap_blocks_provider_once_reached(monkeypatch):
    monkeypatch.setenv("MAX_DAILY_USD_OPENAI", "1.00")
    _seed_spend("openai", 1.20)  # e.g. written by another server process
    calls = mock_client(monkeypatch, lambda req: gemini_reply("fine"))
    with pytest.raises(Exception, match="Daily openai cap of \\$1.00 reached"):
        await call("openai_ask", prompt="x")
    assert calls == []  # no request was sent
    out = await call("gemini_ask", prompt="x")  # other provider unaffected
    assert out["text"] == "fine"


async def test_overall_cap_counts_all_cloud(monkeypatch):
    monkeypatch.setenv("MAX_DAILY_USD", "2")
    _seed_spend("openai", 1.5)
    _seed_spend("gemini", 0.6)
    _seed_spend("local", 99)  # local never counts
    mock_client(monkeypatch, lambda req: gemini_reply("x"))
    with pytest.raises(Exception, match="cloud cap"):
        await call("gemini_ask", prompt="x")


async def test_yesterdays_spend_does_not_count(monkeypatch):
    monkeypatch.setenv("MAX_DAILY_USD_GEMINI", "1")
    with usage.log_path().open("a") as fh:
        fh.write(json.dumps({"ts": "2000-01-01T10:00:00+00:00", "provider": "gemini", "cost_usd": 50}) + "\n")
    mock_client(monkeypatch, lambda req: gemini_reply("ok"))
    assert (await call("gemini_ask", prompt="x"))["text"] == "ok"


async def test_cap_with_unpriced_model_fails_closed(monkeypatch):
    monkeypatch.setenv("MAX_DAILY_USD_OPENAI", "5")
    mock_client(monkeypatch, lambda req: gemini_reply("x"))
    with pytest.raises(Exception, match="no price for model 'mystery-model'"):
        await call("openai_ask", prompt="x", model="mystery-model")


async def test_prices_file_overrides(monkeypatch):
    (usage.home() / "prices.json").write_text(json.dumps({"gemini-3.5-flash": {"input": 0, "output": 1}}))
    mock_client(monkeypatch, lambda req: gemini_reply("x", 1_000_000, 1_000_000))
    out = await call("gemini_ask", prompt="x")
    assert out["usage"]["cost_usd"] == pytest.approx(1.0)


# ------------------------------- input_files ------------------------------- #
async def test_input_files_are_read_by_server(monkeypatch, isolated):
    (isolated / "brief.md").write_text("Quarterly numbers: 42")
    calls = mock_client(monkeypatch, lambda req: gemini_reply("ok"))
    await call("gemini_ask", prompt="Summarise the file.", input_files=["brief.md"])
    sent = json.loads(calls[0].content)["contents"][0]["parts"][0]["text"]
    assert '<file path="brief.md">\nQuarterly numbers: 42\n</file>' in sent
    assert sent.endswith("Summarise the file.")


@pytest.mark.parametrize("name", [".env", "id_rsa", "server.pem", "credentials.json", ".ssh/config"])
async def test_secret_files_refused(monkeypatch, isolated, name):
    target = isolated / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("KEY=abc")
    mock_client(monkeypatch, lambda req: gemini_reply("x"))
    with pytest.raises(Exception, match="secrets file"):
        await call("openai_ask", prompt="x", input_files=[name])


async def test_files_outside_project_refused(monkeypatch, isolated, tmp_path):
    (tmp_path / "outside.txt").write_text("nope")
    mock_client(monkeypatch, lambda req: gemini_reply("x"))
    with pytest.raises(Exception, match="outside the allowed folders"):
        await call("local_ask", prompt="x", input_files=["../outside.txt"])


async def test_allowed_dirs_env_extends_access(monkeypatch, tmp_path):
    other = tmp_path / "docs"
    other.mkdir()
    (other / "a.txt").write_text("hello")
    monkeypatch.setenv("MODEL_ORCHESTRA_ALLOWED_DIRS", str(other))
    assert files.attach("q", [str(other / "a.txt")]).startswith('<file path="a.txt">')


async def test_binary_and_oversize_refused(monkeypatch, isolated):
    (isolated / "img.bin").write_bytes(b"\x89PNG\x00\x00")
    monkeypatch.setenv("MODEL_ORCHESTRA_MAX_FILE_KB", "1")
    (isolated / "big.txt").write_text("x" * 5000)
    with pytest.raises(files.FileAccessError, match="binary"):
        files.attach("q", ["img.bin"])
    with pytest.raises(files.FileAccessError, match="over the 1 KB limit"):
        files.attach("q", ["big.txt"])


async def test_remote_server_has_no_file_access(monkeypatch, isolated):
    (isolated / "a.txt").write_text("x")
    monkeypatch.setattr(files, "REMOTE", True)
    with pytest.raises(files.FileAccessError, match="File access is disabled"):
        files.attach("q", ["a.txt"])


# --------------------- structured output on cloud models ------------------- #
async def test_gemini_native_schema_and_search_fallback(monkeypatch):
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return gemini_reply('```json\n{"n": 3}\n```')

    mock_client(monkeypatch, handler)
    out = await call("gemini_ask", prompt="count", json_schema=schema)
    assert out["data"] == {"n": 3}
    assert bodies[0]["generationConfig"]["responseJsonSchema"] == schema
    await call("gemini_ask", prompt="count", json_schema=schema, google_search=True)
    assert "responseJsonSchema" not in bodies[1]["generationConfig"]
    assert "JSON Schema" in bodies[1]["contents"][0]["parts"][0]["text"]


async def test_openai_native_schema(monkeypatch):
    schema = {"type": "object", "required": ["ok"]}

    def handler(req):
        body = json.loads(req.content)
        assert body["text"]["format"]["type"] == "json_schema"
        assert body["text"]["format"]["schema"] == schema
        return httpx.Response(200, json={"output": [{"type": "message", "content": [
            {"type": "output_text", "text": '{"ok": true}'}]}], "usage": {"input_tokens": 10, "output_tokens": 5}})

    mock_client(monkeypatch, handler)
    out = await call("openai_ask", prompt="x", json_schema=schema)
    assert out["valid"] is True and out["data"] == {"ok": True}
    assert out["usage"]["cost_usd"] == pytest.approx((10 * 10 + 5 * 50) / 1e6)


async def test_home_or_root_cwd_is_not_a_default_root(monkeypatch, tmp_path):
    monkeypatch.setattr(files.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.chdir(tmp_path)
    assert files.allowed_roots() == []
    monkeypatch.chdir("/")
    assert files.allowed_roots() == []
    with pytest.raises(files.FileAccessError, match="MODEL_ORCHESTRA_ALLOWED_DIRS"):
        files.attach("q", ["etc/hosts"])
