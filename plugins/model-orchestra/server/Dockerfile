# Remote deployment (for Claude Managed Agents or any remote MCP client).
# Gemini and OpenAI work here; the local model only works if OLLAMA_HOST points
# at an Ollama instance this container can reach (e.g. through a private tunnel).
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
ENV PORT=8000
EXPOSE 8000
# MCP_AUTH_TOKEN, GEMINI_API_KEY, OPENAI_API_KEY must be supplied at runtime.
CMD ["sh", "-c", "model-orchestra --transport http --host 0.0.0.0 --port ${PORT}"]
