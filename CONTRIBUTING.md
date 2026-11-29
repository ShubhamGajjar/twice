# Contributing

Thanks for helping. A few ground rules first.

## Never commit real session data

Session logs contain secrets, private code and other people's names. Tests build synthetic
sessions with the helpers in `tests/conftest.py`. If you found a false positive or a miss in
your own logs, rewrite it as a synthetic example before opening an issue or pull request.

## Setup

```bash
git clone https://github.com/ShubhamGajjar/twice && cd twice
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev,llm]"
pytest -q
ruff check src tests   # if you have ruff installed
```

## Good first contributions

- **Signal rules.** Add or tune a rule in `src/twice/signals.py`, with test cases in
  `tests/test_signals.py` for messages it should and shouldn't flag. Rules for other languages
  are welcome; give them a language suffix (for example `i_said_es`).
- **A new agent.** Two parts, each useful on its own:
  - *Reading its logs:* an adapter in `src/twice/sources/` exposing `SOURCE`, `LABEL`,
    `default_root()`, `discover(root)` and `load_sessions(path)`, which returns `Session`s of
    `Event`s (see `codex.py` for a compact one, `_common.py` for shared helpers), registered in
    `sources/__init__.py`. Give it a folder override that tests can point at an empty place
    (`tests/conftest.py` does this for every agent), and synthetic logs shaped like the real ones,
    as in `tests/test_sources.py`.
  - *Replaying with it:* a runner in `src/twice/runners.py` with `rules_file()`, `problem()`,
    `preview()` and `run()`, which parses the agent's headless output into an `AgentRun` and
    reports tool calls under Claude Code's names (add the agent's tool names to `CANONICAL`).
    Document what it isolates and what it can't.
  Agents that would help: Cursor's CLI, Aider, Amp, Goose. (Antigravity's logs are encrypted.)
- **Redaction.** New secret formats for `src/twice/redact.py`, each with a test.

## Pull requests

- Keep changes focused and include tests.
- Explain any change to scoring weights with evidence: labeled examples or `twice score`
  output (numbers only, no quotes from real sessions).
