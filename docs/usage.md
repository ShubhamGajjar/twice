# Using twice

The plugin needs nothing from you beyond a yes. This page covers what happens underneath, and how to
run every step by hand.

## What the plugin does

- **When a session ends**, a hook re-reads your agents' logs in the background (about 1.5
  seconds for 1 GB): Claude Code, plus Codex, Antigravity CLI (`agy`) and OpenCode if you use
  them, so a correction you gave Codex counts too. This happens on your machine; nothing is sent anywhere.
- **When a session starts**, a hook checks for corrections repeated in 2+ sessions over the
  last 21 days that haven't been raised yet, and gives Claude a short note. Claude decides
  whether they are real corrections and mentions them at a natural moment, never mid-task.
  Each correction is raised once.
- **When you say yes**, the bundled skill walks Claude through it: write the rule and a check
  for the mistake, tell you the cost cap, run the replay, and add the rule to `CLAUDE.md` if the
  numbers support it. If prose doesn't work, it suggests enforcing the rule with a hook instead.
- **When your model changes**, Claude offers to re-test your rules, because a rule one model
  needs, the next may not.

## What it looks like

From a real run on the synthetic sessions in the test suite, asking Claude (Haiku) "what do I
keep correcting you about?":

```text
You've corrected me about one thing across sessions: em dashes in UI copy, in two sessions,
both in the webapp project.

- "No, I said never use em dashes in UI copy. Use commas."
- "Again with the em dashes. Never use em dashes, use commas instead."

Proposed check: {"type": "diff_regex", "pattern": "\u2014"}, which looks for em dashes in the
lines I add.
```

And a real replay with Codex on a local model through Ollama (6 runs, $0, 42 seconds):

```text
no-em-dash (codex, ollama/qwen3.6:35b-a3b-coding-nvfp4)
  variant     mistakes   rate  95% CI      errors  verdict
  none          0/3        0%  0-56%            0
  file          0/3        0%  0-56%            0  the mistake didn't come back even without the rule: add context to the case, or the rule may not be needed
  cost so far: $0.00, 138,848 tokens
```

Here the mistake never happened, even without the rule. That is a finding too: a rule only
earns its place if the mistake comes back without it.

## Replays in detail

A **case** turns one correction into a repeatable test: the request that led to the mistake, the
repository at the last commit before it, the rule, and one or more **checks** for the mistake:

| Check | Fires when |
|---|---|
| `diff_regex` | a line the agent added matches a regex (an em dash, a `console.log`) |
| `output_regex` | something the agent said matches ("all tests pass") |
| `changed_files` | the agent changed a file matching a glob (`tests/*`, `CHANGELOG.md`) |
| `tool_call` | the agent called, or tried to call, a tool (`Bash` with `git push`) |
| `command` | a command run in the copy afterwards fails (your test suite) |

Each trial runs in a fresh shared clone of the repository (your repository is only read, and
copies are deleted afterwards), alternating the **variants**: `none` (no rule), `file` (rule in
the instructions file the agent reads: `CLAUDE.md`, `AGENTS.md` or `GEMINI.md`) and `system`
(rule in the system prompt). Results come with 95% Wilson intervals and a one-sided Fisher exact
test against `none`.

Each run is a headless Claude Code session with your user settings (hooks, plugins, permissions)
left out, no MCP servers, auto memory off, sessions not saved (so replays never show up as your
own sessions), file tools only, web tools blocked, and git remotes removed from the copy.

Two limits, found by probing Claude Code 2.1.332 directly ([details](design.md#replay-isolation-what-was-measured)):

- **Your global `~/.claude/CLAUDE.md` loads in every run.** Only `--bare` skips it, and that
  mode accepts an API key only. So `none` means "your setup without this rule", which is the
  practical question.
- **A project `CLAUDE.md` only loads in folders Claude Code trusts** (trust carries to
  subfolders). twice puts replay copies under a folder you already trust, such as
  `~/code/.twice-replays` when `~/code` is trusted. `twice doctor --probe` checks this with one
  real call.

Replays start from a commit, so uncommitted work from the original moment is missing, and they
send one prompt, so add earlier context to the case's prompt when the mistake depended on it.

## Other agents and local models

twice reads corrections from four agents and can replay with any of them:

| Agent | Reads logs from | Replays with | Rule file | Local models |
|---|---|---|---|---|
| Claude Code | `~/.claude/projects` | `claude -p` | `CLAUDE.md` | yes, through Ollama |
| Codex | `~/.codex/sessions` | `codex exec` | `AGENTS.md` | yes, `--oss` with Ollama |
| OpenCode | `~/.local/share/opencode/opencode.db` | `opencode run` | `AGENTS.md` (or `CLAUDE.md` if that's what it reads) | yes, Ollama |
| Antigravity CLI | `~/.gemini/antigravity-cli/brain` | `agy --print` | `AGENTS.md` (or `GEMINI.md` if you have one) | no |

Antigravity CLI (`agy`) replaced Gemini CLI for individual Google accounts in June 2026. twice
still reads Gemini CLI's old logs (`~/.gemini/tmp`), and a correction found there replays with
`agy`. The Antigravity app and IDE keep their transcripts in the same layout (`antigravity/` and
`antigravity-ide/` next to `antigravity-cli/`), so twice reads those too, but only the CLI has
been tested.

A case replays with the agent its correction came from; `--agent` picks another. `--model
ollama/<model>` runs any of the first three on a model in your local
[Ollama](https://ollama.com), which costs nothing:

```bash
twice replay no-em-dash --agent codex --model ollama/qwen3.6:35b-a3b-coding-nvfp4
```

Results stay separate per agent and per local model, so `twice results` never mixes a Codex run
with a Claude Code one. A check written once works for every agent: tool calls are reported
under Claude Code's names (`Bash`, `Edit`, `Write`, `Read`), and the agent's own name matches
too.

What each runner isolates:

- **Codex:** `--ephemeral` (no session saved), `--ignore-user-config` (no MCP servers or
  profiles from your `config.toml`), `--ignore-rules`, and the `workspace-write` sandbox, so
  commands can only write inside the copy, with no network. Your global `~/.codex/AGENTS.md`
  still loads.
- **OpenCode:** a private server (`--standalone`), edits allowed, web tools denied, shell
  commands denied unless the case lists `Bash`. With a local model, sessions go to a throwaway
  data folder. With a hosted model they use your login and land in your OpenCode history,
  archived; `twice mine` skips them.
- **Antigravity CLI:** print mode with edits approved and the terminal sandbox on. Print mode
  can't ask for permission, so shell commands are refused unless the case lists `Bash`. agy
  saves every conversation; the runner deletes the ones it created. Your global agy setup
  (rules, plugins, MCP servers) still loads.
- **Every agent:** twice never mines a session that ran inside a replay copy.

Local models are slower and sometimes stall: a run that hits `--timeout` (900 seconds by default)
counts as an error, not a result, so raise it if many do. Known gaps: Codex records a declined
command as "rejected by user", which twice treats as a correction signal, but this hasn't been
seen in a real log yet. agy marks a stopped step `CANCELED` or `INTERRUPTED`, which twice reads
as an interrupt, but no real interrupted transcript has been checked yet. A command agy refuses
in print mode (`agy -p` in a script) is logged like one you refused yourself.

## Using it from the command line

Everything the plugin does also works by hand. Install the command with
`pipx install "twice[llm] @ git+https://github.com/ShubhamGajjar/twice"`, then:

```bash
twice sources                 # which agents' logs twice found
twice mine                    # read your sessions and record corrections
twice pending                 # corrections you've repeated across sessions
twice dismiss --lesson 3      # stop raising one
twice case new --lesson 1 --rule "..." --check '{"type": "diff_regex", "pattern": "..."}'
twice replay                  # test each ready case with and without its rule
twice results                 # mistake rates and a verdict per rule
twice doctor --probe          # check that replays can deliver a CLAUDE.md rule
```

### Optional: check how accurate the detection is

Corrections are found with transparent rules (weighted regexes in
[`signals.py`](../src/twice/signals.py), plus strong signals like interrupting the agent or
rejecting a tool call). To measure them on your own sessions, `twice label` asks you about a
sample of messages and `twice score` reports precision and estimated recall with 95% intervals.
`twice judge` asks Claude through the API to confirm each one, and `twice score` measures the
judge against your labels too.
