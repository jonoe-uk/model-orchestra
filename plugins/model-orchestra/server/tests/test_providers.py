import json

import httpx
import pytest

from model_orchestra import server

from conftest import call, mock_client


async def test_gemini_grounded(monkeypatch):
    def handler(req):
        assert req.url.path.endswith("/models/gemini-3.5-flash:generateContent")
        assert req.headers["x-goog-api-key"] == "g-test"
        body = json.loads(req.content)
        assert body["tools"] == [{"google_search": {}}]
        assert body["systemInstruction"]["parts"][0]["text"] == "be brief"
        return httpx.Response(200, json={
            "candidates": [{
                "content": {"parts": [{"text": "thinking...", "thought": True}, {"text": "Answer."}]},
                "finishReason": "STOP",
                "groundingMetadata": {"groundingChunks": [{"web": {"uri": "https://x.test", "title": "X"}}]},
            }],
            "usageMetadata": {"totalTokenCount": 10},
        })

    mock_client(monkeypatch, handler)
    out = await call("gemini_ask", prompt="q", system="be brief", google_search=True)
    assert out["text"] == "Answer."
    assert out["sources"] == [{"title": "X", "url": "https://x.test"}]


async def test_openai_parses_output_text(monkeypatch):
    def handler(req):
        assert req.url.path == "/v1/responses"
        body = json.loads(req.content)
        assert body["reasoning"] == {"effort": "high"} and body["store"] is False
        return httpx.Response(200, json={
            "model": "gpt-6-astra", "status": "completed",
            "output": [
                {"type": "reasoning", "summary": []},
                {"type": "message", "content": [{"type": "output_text", "text": "Hello"}]},
            ],
        })

    mock_client(monkeypatch, handler)
    out = await call("openai_ask", prompt="hi", reasoning_effort="high")
    assert out["text"] == "Hello" and out["status"] == "completed"


async def test_missing_key_is_clear_tool_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    mock_client(monkeypatch, lambda req: httpx.Response(500))
    with pytest.raises(Exception, match="OPENAI_API_KEY is not set"):
        await call("openai_ask", prompt="hi")


async def test_http_error_is_reported(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(429, json={"error": {"message": "rate limited"}}))
    with pytest.raises(Exception, match="HTTP 429.*rate limited"):
        await call("gemini_ask", prompt="q")


SCHEMA = {
    "type": "object",
    "properties": {"label": {"type": "string", "enum": ["lead", "spam"]}},
    "required": ["label"],
    "additionalProperties": False,
}


async def test_local_schema_repairs_once(monkeypatch):
    replies = iter(['{"label": "maybe"}', '{"label": "lead"}'])

    def handler(req):
        body = json.loads(req.content)
        assert body["format"] == SCHEMA and body["stream"] is False
        return httpx.Response(200, json={"message": {"content": next(replies)}, "eval_count": 5})

    calls = mock_client(monkeypatch, handler)
    out = await call("local_ask", prompt="classify", json_schema=SCHEMA)
    assert out["valid"] is True and out["data"] == {"label": "lead"} and out["attempts"] == 2
    repair_msgs = json.loads(calls[1].content)["messages"]
    assert "failed validation" in repair_msgs[-1]["content"]


async def test_local_schema_is_also_in_the_prompt(monkeypatch):
    # Some Ollama runners ignore `format`; the model must still see the expected shape.
    def handler(req):
        body = json.loads(req.content)
        assert body["format"] == SCHEMA
        assert json.dumps(SCHEMA) in body["messages"][-1]["content"]
        return httpx.Response(200, json={"message": {"content": '{"label": "lead"}'}})

    mock_client(monkeypatch, handler)
    out = await call("local_ask", prompt="classify", json_schema=SCHEMA)
    assert out["valid"] is True


async def test_local_schema_gives_up_and_says_so(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(200, json={"message": {"content": "not json"}}))
    out = await call("local_ask", prompt="classify", json_schema=SCHEMA)
    assert out["valid"] is False and len(out["validation_errors"]) == 2


async def test_local_unreachable(monkeypatch):
    def handler(req):
        raise httpx.ConnectError("refused")

    mock_client(monkeypatch, handler)
    with pytest.raises(Exception, match="ollama serve"):
        await call("local_ask", prompt="hi")


async def test_bad_schema_rejected(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(200))
    with pytest.raises(Exception, match="not a valid JSON Schema"):
        await call("local_ask", prompt="hi", json_schema={"type": "nonsense"})


async def test_cross_check_reports_partial_failure(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")

    def handler(req):
        if "generateContent" in req.url.path:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "G"}]}}]})
        return httpx.Response(200, json={"message": {"content": "L"}})

    mock_client(monkeypatch, handler)
    out = await call("cross_check", prompt="q", models=["gemini", "openai", "local"])
    answers = out["answers"]
    assert answers["gemini"]["text"] == "G"
    assert answers["local"]["text"] == "L"
    assert "OPENAI_API_KEY" in answers["openai"]["error"]


async def test_status_lists_local_models(monkeypatch):
    mock_client(monkeypatch, lambda req: httpx.Response(200, json={"models": [{"name": "llama3.1:latest"}]}))
    out = await call("providers_status")
    assert out["gemini"]["configured"] is True
    assert out["local"]["reachable"] is True and out["local"]["model_installed"] is True


async def test_http_auth_guard(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "secret")
    app = server.build_http_app("0.0.0.0")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/mcp", json={})
        assert r.status_code == 401


def test_refuses_public_without_token(monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        server.build_http_app("0.0.0.0")
