# Using twice

The plugin needs nothing from you beyond a yes. This page covers what happens underneath, and how to
run every step by hand.

## What the plugin does

- **When a session ends**, a hook re-reads your Claude Code logs in the background (about 1.5
  seconds for 1 GB). This happens on your machine; nothing is sent anywhere.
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

And a real replay on a toy repository (4 sessions, $0.01, 20 seconds):

```text
no-em-dash
  variant     mistakes   rate  95% CI      errors  verdict
  none          0/2        0%  0-66%            0
  claude_md     0/2        0%  0-66%            0  too few runs (need 3+ per variant)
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
copies are deleted afterwards), alternating the **variants**: `none` (no rule), `claude_md` (rule
in the project's `CLAUDE.md`) and `system` (rule in the system prompt). Results come with 95%
Wilson intervals and a one-sided Fisher exact test against `none`.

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

## Using it from the command line

Everything the plugin does also works by hand. Install the command with
`pipx install "twice[llm] @ git+https://github.com/ShubhamGajjar/twice"`, then:

```bash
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
