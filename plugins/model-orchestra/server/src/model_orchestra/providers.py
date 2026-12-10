"""Clients for the non-Claude models, behind one call path: `ask()`.

`ask()` does, for every provider:
  1. spending-cap check (cloud providers)
  2. the HTTP call, timed
  3. optional JSON Schema: native structured output where the provider supports
     it, then local validation and one repair round
  4. a usage-log entry (tokens, cost, latency, outcome; never the prompt)
"""

from __future__ import annotations

import json
import os
from typing import Any, Awaitable, Callable

import httpx
import jsonschema

from . import usage
from .usage import BudgetExceeded

DEFAULT_MODELS = {
    # Override with GEMINI_MODEL / OPENAI_MODEL / LOCAL_MODEL; model names change often.
    "gemini": "gemini-3.5-flash",
    "openai": "gpt-6-astra",
    "local": "llama3.1",
}
PROVIDERS = tuple(DEFAULT_MODELS)

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
OPENAI_BASE = "https://api.openai.com/v1"


class ProviderError(RuntimeError):
    """A provider could not answer. The message is safe to show to the model."""


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or default


def default_model(provider: str) -> str:
    return _env(f"{provider.upper()}_MODEL", DEFAULT_MODELS[provider])  # type: ignore[return-value]


def gemini_model() -> str:
    return default_model("gemini")


def openai_model() -> str:
    return default_model("openai")


def local_model() -> str:
    return default_model("local")


def ollama_host() -> str:
    return _env("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")  # type: ignore[union-attr]


def make_client() -> httpx.AsyncClient:
    """Factory so tests can swap in a mock transport."""
    timeout = float(_env("MODEL_ORCHESTRA_TIMEOUT", "180"))  # type: ignore[arg-type]
    return httpx.AsyncClient(timeout=timeout)


def parse_target(spec: str) -> tuple[str, str]:
    """'gemini' -> ('gemini', default); 'local:qwen3:32b' -> ('local', 'qwen3:32b')."""
    provider, _, model = spec.partition(":")
    provider = provider.strip().lower()
    if provider not in PROVIDERS:
        raise ProviderError(f"Unknown provider '{provider}'. Use one of: {', '.join(PROVIDERS)}.")
    return provider, (model.strip() or default_model(provider))


def _check(response: httpx.Response, provider: str) -> dict[str, Any]:
    if response.status_code >= 400:
        detail = response.text[:500]
        try:
            detail = json.dumps(response.json().get("error", response.json()))[:500]
        except ValueError:
            pass
        raise ProviderError(f"{provider} returned HTTP {response.status_code}: {detail}")
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderError(f"{provider} returned a non-JSON response") from exc


def _schema_instruction(schema: dict[str, Any]) -> str:
    return ("\n\nReturn only a JSON value matching this JSON Schema, with no prose or code fences:\n"
            + json.dumps(schema))


# --------------------------------------------------------------------------- #
# Raw provider calls -> {"text", "input_tokens", "output_tokens", ...extras}
# --------------------------------------------------------------------------- #
async def _raw_gemini(client, prompt, *, system, model, json_schema, max_output_tokens,
                      google_search=False, **_):
    key = _env("GEMINI_API_KEY")
    if not key:
        raise ProviderError("GEMINI_API_KEY is not set, so Gemini is unavailable.")
    generation: dict[str, Any] = {"maxOutputTokens": max_output_tokens}
    if json_schema is not None:
        if google_search:  # search grounding + native schema may not combine; ask in the prompt instead
            prompt += _schema_instruction(json_schema)
        else:
            generation["responseMimeType"] = "application/json"
            generation["responseJsonSchema"] = json_schema
    body: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": generation,
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if google_search:
        body["tools"] = [{"google_search": {}}]

    data = _check(await client.post(
        f"{GEMINI_BASE}/models/{model}:generateContent",
        headers={"x-goog-api-key": key}, json=body,
    ), "Gemini")

    candidates = data.get("candidates") or []
    if not candidates:
        raise ProviderError(f"Gemini returned no answer (feedback: {data.get('promptFeedback')}).")
    first = candidates[0]
    parts = (first.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    grounding = first.get("groundingMetadata") or {}
    sources = [
        {"title": (c.get("web") or {}).get("title"), "url": c["web"]["uri"]}
        for c in grounding.get("groundingChunks") or [] if (c.get("web") or {}).get("uri")
    ]
    meta = data.get("usageMetadata") or {}
    out = {
        "text": text,
        "sources": sources,
        "finish_reason": first.get("finishReason"),
        "input_tokens": meta.get("promptTokenCount"),
        # thinking tokens are billed as output
        "output_tokens": (meta.get("candidatesTokenCount") or 0) + (meta.get("thoughtsTokenCount") or 0),
    }
    if grounding.get("webSearchQueries"):
        out["search_queries"] = len(grounding["webSearchQueries"])
    return out


async def _raw_openai(client, prompt, *, system, model, json_schema, max_output_tokens,
                      reasoning_effort=None, **_):
    key = _env("OPENAI_API_KEY")
    if not key:
        raise ProviderError("OPENAI_API_KEY is not set, so OpenAI is unavailable.")
    body: dict[str, Any] = {"model": model, "input": prompt,
                            "max_output_tokens": max_output_tokens, "store": False}
    if system:
        body["instructions"] = system
    if reasoning_effort:
        body["reasoning"] = {"effort": reasoning_effort}
    if json_schema is not None:
        body["text"] = {"format": {"type": "json_schema", "name": "output",
                                   "schema": json_schema, "strict": False}}

    data = _check(await client.post(
        f"{OPENAI_BASE}/responses", headers={"Authorization": f"Bearer {key}"}, json=body,
    ), "OpenAI")

    texts = [
        c.get("text", "")
        for item in data.get("output") or [] if item.get("type") == "message"
        for c in item.get("content") or [] if c.get("type") == "output_text"
    ]
    meta = data.get("usage") or {}
    return {
        "text": "".join(texts),
        "model": data.get("model", model),
        "status": data.get("status"),
        "incomplete_reason": (data.get("incomplete_details") or {}).get("reason"),
        "input_tokens": meta.get("input_tokens"),
        "output_tokens": meta.get("output_tokens"),
    }


async def _raw_local(client, prompt, *, system, model, json_schema, max_output_tokens, **_):
    if json_schema is not None:
        # Some Ollama runners ignore `format`, so state the schema in the prompt as well.
        prompt += _schema_instruction(json_schema)
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}]
    body: dict[str, Any] = {"model": model, "messages": messages, "stream": False,
                            "options": {"num_predict": max_output_tokens}}
    if json_schema is not None:
        body["format"] = json_schema
    try:
        response = await client.post(f"{ollama_host()}/api/chat", json=body)
    except httpx.ConnectError as exc:
        raise ProviderError(
            f"Can't reach Ollama at {ollama_host()}. Is `ollama serve` running on this machine?"
        ) from exc
    data = _check(response, "Ollama")
    return {
        "text": (data.get("message") or {}).get("content", ""),
        "input_tokens": data.get("prompt_eval_count"),
        "output_tokens": data.get("eval_count"),
    }


_RAW: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "gemini": _raw_gemini, "openai": _raw_openai, "local": _raw_local,
}


# --------------------------------------------------------------------------- #
# The one call path
# --------------------------------------------------------------------------- #
def check_schema(json_schema: dict[str, Any] | None) -> None:
    if json_schema is None:
        return
    try:
        jsonschema.Draft202012Validator.check_schema(json_schema)
    except jsonschema.SchemaError as exc:
        raise ProviderError(f"json_schema is not a valid JSON Schema: {exc.message}") from exc


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t.strip()


def validate_json(text: str, schema: dict[str, Any]) -> tuple[Any, str | None]:
    try:
        value = json.loads(_strip_fences(text))
    except ValueError as exc:
        return None, f"not valid JSON ({exc})"
    error = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(value))
    if error is None:
        return value, None
    where = "/".join(str(p) for p in error.absolute_path) or "(root)"
    return None, f"at {where}: {error.message}"


async def ask(
    provider: str,
    client: httpx.AsyncClient,
    prompt: str,
    *,
    system: str | None = None,
    model: str | None = None,
    json_schema: dict[str, Any] | None = None,
    max_output_tokens: int = 8192,
    max_repairs: int = 1,
    tool: str = "ask",
    **options: Any,
) -> dict[str, Any]:
    if provider not in _RAW:
        raise ProviderError(f"Unknown provider '{provider}'.")
    model = model or default_model(provider)
    check_schema(json_schema)

    attempts, errors = 0, []
    tokens_in = tokens_out = 0
    started = usage.now_ms()
    current = prompt
    result: dict[str, Any] = {}
    try:
        while True:
            usage.check_budget(provider, model)
            attempts += 1
            result = await _RAW[provider](client, current, system=system, model=model,
                                          json_schema=json_schema,
                                          max_output_tokens=max_output_tokens, **options)
            tokens_in += result.pop("input_tokens", None) or 0
            tokens_out += result.pop("output_tokens", None) or 0
            if json_schema is None:
                break
            value, error = validate_json(result["text"], json_schema)
            if error is None:
                result.update(data=value, valid=True)
                break
            errors.append(error)
            if attempts > max_repairs:
                result.update(valid=False, validation_errors=errors)
                break
            current = (f"{prompt}\n\n---\nYour previous answer was:\n{result['text']}\n\n"
                       f"It failed validation: {error}. Return only the corrected JSON, nothing else.")
    except (ProviderError, BudgetExceeded) as exc:
        usage.record({"tool": tool, "provider": provider, "model": model, "ok": False,
                      "error": str(exc)[:200], "attempts": attempts,
                      "input_tokens": tokens_in, "output_tokens": tokens_out,
                      "cost_usd": usage.cost(provider, model, tokens_in, tokens_out) if attempts else 0,
                      "latency_ms": round(usage.now_ms() - started)})
        raise

    spent = usage.cost(provider, model, tokens_in, tokens_out)
    latency = round(usage.now_ms() - started)
    usage.record({"tool": tool, "provider": provider, "model": result.get("model", model), "ok": True,
                  "attempts": attempts, "valid": result.get("valid"),
                  "input_tokens": tokens_in, "output_tokens": tokens_out, "cost_usd": spent,
                  "latency_ms": latency, "search_queries": result.get("search_queries")})
    return {
        "provider": provider,
        "model": model,
        **result,
        "attempts": attempts,
        "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out,
                  "cost_usd": spent, "latency_s": round(latency / 1000, 2)},
    }


async def local_models(client: httpx.AsyncClient) -> list[str]:
    response = await client.get(f"{ollama_host()}/api/tags", timeout=5)
    data = _check(response, "Ollama")
    return [m.get("name") for m in data.get("models") or []]
