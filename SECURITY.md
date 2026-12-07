# Security policy

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository. We aim to reply within
7 days and will credit you in the release notes unless you prefer otherwise.

## In scope

- Reading files outside the allowed folders, or reading files the deny-list should
  refuse (`.env`, keys, `.ssh`, credentials), through `input_files`, `input_file` or
  `output_path`.
- Any way secrets or local-only data reach a cloud provider without the caller
  asking for it (for example `local_batch` escalating when `escalate_to` is empty).
- Getting past the bearer-token check in HTTP mode, or the server starting on a
  public interface without `MCP_AUTH_TOKEN`.
- Getting past the daily spending caps.
- Prompts, file contents or answers showing up in the usage log.
- API keys returned by any tool.

## Out of scope

- What Gemini, OpenAI or Ollama do with data you choose to send them.
- Prompt injection in model output that Claude then acts on. This is a known limit
  of all LLM tools. Hardening is on the roadmap, but reports with a concrete
  bypass of the server's own checks are still welcome.

## Supported versions

Only the latest release gets security fixes.
