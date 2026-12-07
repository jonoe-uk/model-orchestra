# Contributing

Thanks for helping. Bug reports, fixes and small focused features are all welcome.
For anything large, open an issue first so we can agree the approach.

## Set up

You need [uv](https://docs.astral.sh/uv/). Ollama and API keys are **not** needed to run the tests.

```bash
cd plugins/model-orchestra/server
uv run --extra test pytest -q        # all HTTP is mocked, no network
uv run model-orchestra               # run the stdio server by hand
```

To try your changes in Claude Code, add your checkout as a local marketplace:

```
/plugin marketplace add /path/to/model-orchestra
/plugin install model-orchestra@model-orchestra
```

## Ground rules

- **Every provider call goes through `providers.ask()`**, so spending caps, schema
  validation and usage logging always apply. Don't add a second call path.
- **Tests never touch the network.** Mock HTTP through `providers.make_client`
  (see `server/tests/conftest.py` for the fixtures).
- **Never log prompts, files or answers.** The usage log holds metadata only.
- **Privacy is the default.** Nothing should send data to a cloud provider unless the
  caller asked for it (for example via `escalate_to`).
- **Caps fail closed.** If a capped model has no known price, refuse the call.
- **Keep versions in sync** when releasing: `server/pyproject.toml`,
  `server/src/model_orchestra/__init__.py`, `.claude-plugin/plugin.json` and
  `.claude-plugin/marketplace.json`. CI checks this.

## Pull requests

- One change per PR, with a test that fails without it.
- `uv run --extra test pytest -q` passes locally.
- Add a line to `CHANGELOG.md` under "Unreleased".
- Update the README if you change a tool, argument or environment variable.
