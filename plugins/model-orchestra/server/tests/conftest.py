import json

import httpx
import pytest

from model_orchestra import files, providers, server, usage


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Fresh keys, log folder and project folder for every test."""
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    monkeypatch.setenv("OPENAI_API_KEY", "o-test")
    for name in ("GEMINI_MODEL", "OPENAI_MODEL", "LOCAL_MODEL", "MAX_DAILY_USD", "MAX_DAILY_USD_GEMINI",
                 "MAX_DAILY_USD_OPENAI", "MODEL_ORCHESTRA_ALLOWED_DIRS", "MCP_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("MODEL_ORCHESTRA_HOME", str(home))
    monkeypatch.chdir(project)
    monkeypatch.setattr(files, "REMOTE", False)
    usage._ledger.reset()
    return project


def mock_client(monkeypatch, handler):
    """Route every provider HTTP call through `handler(request) -> httpx.Response`."""
    calls = []

    def wrapped(request):
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(
        providers, "make_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(wrapped)),
    )
    return calls


async def call(tool, **kwargs):
    result = await server.mcp.call_tool(tool, kwargs)
    structured = getattr(result, "structured_content", None)
    if structured is None and isinstance(result, tuple):
        structured = result[1]
    if isinstance(structured, dict) and set(structured) == {"result"}:
        structured = structured["result"]
    return structured


def log_entries():
    path = usage.log_path()
    return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []


def gemini_reply(text, prompt_tokens=1000, out_tokens=100):
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": prompt_tokens, "candidatesTokenCount": out_tokens},
    })


def ollama_reply(text):
    return httpx.Response(200, json={"message": {"content": text}, "prompt_eval_count": 50, "eval_count": 10})
