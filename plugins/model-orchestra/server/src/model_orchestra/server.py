"""model-orchestra MCP server.

Claude stays the orchestrator. This server gives it extra "hands": Gemini (with
optional Google Search grounding), OpenAI, and a local model through Ollama,
plus batch processing with escalation, usage logging and spending caps.

Run locally over stdio (Claude Code / Claude Desktop):
    model-orchestra
Run as a remote server for Managed Agents (requires MCP_AUTH_TOKEN):
    model-orchestra --transport http --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import os
import sys
from typing import Annotated, Any, Literal

from pydantic import Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__, batch, files, providers, usage
from .files import FileAccessError
from .providers import ProviderError
from .usage import BudgetExceeded

INSTRUCTIONS = """\
Tools for delegating work from Claude to other models. Claude remains responsible
for the final answer: review every result before using it.
- gemini_ask: Google-grounded web facts (google_search=true), Google-ecosystem know-how.
- openai_ask: an independent second opinion, e.g. on business strategy, pricing or copy.
- local_ask: one private or small job on the user's machine (Ollama).
- local_batch: many items through one template + JSON schema; low-confidence items
  escalate to stronger models; returns a summary and writes full results to a file.
- cross_check: the same question to several models in parallel; compare, then decide.
- usage_report: calls, tokens, cost and pass rates per model; today's spend vs caps.
- providers_status: which providers are configured and reachable.
Pass input_files (paths) instead of pasting documents into the prompt: it saves tokens.
Never send secrets, credentials or client-confidential data to gemini or openai.
"""

mcp = MCPServer("model-orchestra", instructions=INSTRUCTIONS, version=__version__)

_EXTERNAL = ToolAnnotations(read_only_hint=True, open_world_hint=True, destructive_hint=False)
_LOCAL = ToolAnnotations(read_only_hint=True, open_world_hint=False, destructive_hint=False)

Prompt = Annotated[str, Field(description="Self-contained brief: goal, input, output format, acceptance criteria. The model sees nothing else.")]
System = Annotated[str | None, Field(description="Optional system instruction / role for the model.")]
ModelOverride = Annotated[str | None, Field(description="Optional model ID; defaults to the server's configured model.")]
MaxTokens = Annotated[int, Field(ge=64, le=65536, description="Cap on output tokens (includes reasoning tokens for thinking models).")]
InputFiles = Annotated[
    list[str] | None,
    Field(description="Paths of text files to include before the prompt. The server reads them, so you "
          "don't paste their contents (saves your tokens). Relative paths resolve from the project folder."),
]
Schema = Annotated[
    dict[str, Any] | None,
    Field(description="JSON Schema the answer must match. The output is constrained where the provider "
          "supports it, parsed, validated and repaired once; the parsed value is returned in `data`."),
]


async def _guard(coro):
    try:
        return await coro
    except (ProviderError, BudgetExceeded, FileAccessError) as exc:
        raise ToolError(str(exc)) from exc


async def _ask(provider: str, prompt: str, input_files: list[str] | None, tool: str, **kwargs) -> dict[str, Any]:
    async def run():
        full_prompt = files.attach(prompt, input_files)
        async with providers.make_client() as client:
            return await providers.ask(provider, client, full_prompt, tool=tool, **kwargs)
    return await _guard(run())


@mcp.tool(annotations=_EXTERNAL)
async def gemini_ask(
    prompt: Prompt,
    system: System = None,
    google_search: Annotated[bool, Field(description="Ground the answer in live Google Search results and return sources.")] = False,
    input_files: InputFiles = None,
    json_schema: Schema = None,
    model: ModelOverride = None,
    max_output_tokens: MaxTokens = 8192,
) -> dict[str, Any]:
    """Ask Google Gemini. Best for current facts with Google Search grounding (returns
    source URLs) and Google-ecosystem questions (Google Ads, Analytics, Cloud, Apps
    Script). It cannot see the user's Gmail/Drive/Calendar; use Claude's own Google
    connectors for those."""
    return await _ask("gemini", prompt, input_files, "gemini_ask", system=system, model=model,
                      json_schema=json_schema, google_search=google_search,
                      max_output_tokens=max_output_tokens)


@mcp.tool(annotations=_EXTERNAL)
async def openai_ask(
    prompt: Prompt,
    system: System = None,
    input_files: InputFiles = None,
    json_schema: Schema = None,
    model: ModelOverride = None,
    reasoning_effort: Annotated[
        Literal["low", "medium", "high"] | None,
        Field(description="Optional reasoning effort for reasoning models."),
    ] = None,
    max_output_tokens: MaxTokens = 8192,
) -> dict[str, Any]:
    """Ask an OpenAI model via the Responses API. Use it as an independent second
    opinion (business strategy, pricing, positioning, marketing copy), not as the
    final word: Claude compares and decides. Note: the default model is expensive;
    keep prompts tight."""
    return await _ask("openai", prompt, input_files, "openai_ask", system=system, model=model,
                      json_schema=json_schema, reasoning_effort=reasoning_effort,
                      max_output_tokens=max_output_tokens)


@mcp.tool(annotations=_LOCAL)
async def local_ask(
    prompt: Prompt,
    system: System = None,
    input_files: InputFiles = None,
    json_schema: Schema = None,
    model: ModelOverride = None,
    max_output_tokens: MaxTokens = 4096,
) -> dict[str, Any]:
    """Ask the local model (Ollama on the user's machine) one question. Data never
    leaves the machine and it costs nothing per call. For more than a handful of
    similar items, use local_batch instead. If `valid` is false, do it yourself."""
    return await _ask("local", prompt, input_files, "local_ask", system=system, model=model,
                      json_schema=json_schema, max_output_tokens=max_output_tokens)


@mcp.tool(annotations=_EXTERNAL)
async def local_batch(
    prompt_template: Annotated[str, Field(description="Brief for ONE item; must contain {item}, where each item is inserted.")],
    json_schema: Annotated[dict[str, Any], Field(description="JSON Schema for one item's answer (required). Use enums, required fields and length limits.")],
    items: Annotated[list[str] | None, Field(description="The items, one string each. Use this OR input_file.")] = None,
    input_file: Annotated[str | None, Field(description="Path to items: .txt (one per line), .jsonl (one JSON value per line) or .csv (one row each). Use this OR items.")] = None,
    system: System = None,
    model: Annotated[str | None, Field(description="Local model for the first tier; defaults to LOCAL_MODEL.")] = None,
    escalate_to: Annotated[
        list[str] | None,
        Field(description="Tiers to try, in order, for items that fail the schema or come back below "
              "min_confidence, e.g. ['local:qwen3:32b', 'gemini']. Format 'provider' or 'provider:model'. "
              "Default: none, so unresolved items come back to you. Only add gemini/openai if the data "
              "may leave the machine."),
    ] = None,
    min_confidence: Annotated[float, Field(ge=0, le=1, description="Answers below this confidence escalate.")] = 0.7,
    concurrency: Annotated[int, Field(ge=1, le=32, description="Parallel requests per tier.")] = 4,
    output_path: Annotated[str | None, Field(description="Where to write full JSONL results (inside the project). Default: ~/.model-orchestra/batches/.")] = None,
    max_output_tokens: MaxTokens = 1024,
) -> dict[str, Any]:
    """Run many small, checkable jobs (classify, extract, tag, triage, summarise) through
    the local model in parallel, with each answer schema-validated and self-rated for
    confidence. Weak answers escalate through `escalate_to`; anything still unresolved
    is returned to you. You get counts, cost, a spot-check sample and the unresolved
    items; full results are in `output_file` (read it only if needed)."""
    return await _guard(batch.run_batch(
        prompt_template=prompt_template, json_schema=json_schema, items=items, input_file=input_file,
        system=system, model=model, escalate_to=escalate_to, min_confidence=min_confidence,
        concurrency=concurrency, output_path=output_path, max_output_tokens=max_output_tokens,
    ))


@mcp.tool(annotations=_EXTERNAL)
async def cross_check(
    prompt: Prompt,
    models: Annotated[
        list[Literal["gemini", "openai", "local"]],
        Field(min_length=1, description="Which providers to ask in parallel."),
    ] = ["gemini", "openai"],
    system: System = None,
    input_files: InputFiles = None,
    google_search: Annotated[bool, Field(description="Use Google Search grounding for the Gemini leg.")] = False,
) -> dict[str, Any]:
    """Send the same question to several models in parallel and return every answer
    side by side (failures are reported per model, not raised). Use for high-stakes
    facts or decisions; Claude then reconciles the answers and states which it trusts."""
    full_prompt = await _guard(asyncio.to_thread(files.attach, prompt, input_files))
    unique = list(dict.fromkeys(models))
    async with providers.make_client() as client:
        results = await asyncio.gather(*(
            providers.ask(m, client, full_prompt, system=system, tool="cross_check",
                          **({"google_search": google_search} if m == "gemini" else {}))
            for m in unique
        ), return_exceptions=True)
    return {"answers": {
        name: {"error": str(r)} if isinstance(r, BaseException) else r
        for name, r in zip(unique, results)
    }}


@mcp.tool(annotations=_LOCAL)
async def usage_report(
    days: Annotated[int, Field(ge=1, le=365, description="How many days back to include.")] = 7,
) -> dict[str, Any]:
    """Calls, tokens, estimated cost, failure and schema pass rates, and latency per
    model; calls per tool; today's spend against the daily caps. Use it to decide
    which delegations pay off. Costs are estimates from the price table."""
    return await asyncio.to_thread(usage.report, days)


@mcp.tool(annotations=_LOCAL)
async def providers_status() -> dict[str, Any]:
    """Show which providers are configured, which local models are installed, the
    folders input_files may read, and today's spend vs caps. Makes no paid calls."""
    status: dict[str, Any] = {
        "gemini": {"configured": bool(os.environ.get("GEMINI_API_KEY")), "model": providers.gemini_model(),
                   "priced": usage.price_for("gemini", providers.gemini_model()) is not None},
        "openai": {"configured": bool(os.environ.get("OPENAI_API_KEY")), "model": providers.openai_model(),
                   "priced": usage.price_for("openai", providers.openai_model()) is not None},
        "local": {"host": providers.ollama_host(), "model": providers.local_model()},
        "input_files_allowed_in": [str(p) for p in files.allowed_roots()],
        "caps_usd": usage.caps(),
    }
    async with providers.make_client() as client:
        try:
            installed = await providers.local_models(client)
            wanted = providers.local_model()
            status["local"].update(
                reachable=True, installed_models=installed,
                model_installed=any(n == wanted or n.split(":")[0] == wanted for n in installed),
            )
        except Exception as exc:  # noqa: BLE001 - report, don't fail
            status["local"].update(reachable=False, error=str(exc) or type(exc).__name__)
    return status


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
class BearerAuth:
    """Minimal ASGI guard: every HTTP request must carry `Authorization: Bearer <token>`."""

    def __init__(self, app, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            supplied = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await self.app(scope, receive, send)


def build_http_app(host: str):
    token = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    local_only = host in {"127.0.0.1", "localhost", "::1"}
    if not token and not local_only:
        sys.exit("Refusing to serve on a public interface without MCP_AUTH_TOKEN set.")
    files.REMOTE = True
    app = mcp.streamable_http_app(host=host, stateless_http=True)
    return BearerAuth(app, token) if token else app


def main() -> None:
    parser = argparse.ArgumentParser(description="model-orchestra MCP server")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run("stdio")
        return

    import uvicorn

    uvicorn.run(build_http_app(args.host), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
