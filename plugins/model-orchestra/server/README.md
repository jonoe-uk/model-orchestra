# model-orchestra MCP server

MCP server that lets Claude delegate to Gemini, OpenAI and a local Ollama model.
See the repository README for setup. Quick start:

```bash
uv run model-orchestra                      # stdio, for Claude Code / Claude Desktop
MCP_AUTH_TOKEN=... uv run model-orchestra --transport http --host 0.0.0.0 --port 8000
uv run --extra test pytest                  # tests (no network needed)
```
