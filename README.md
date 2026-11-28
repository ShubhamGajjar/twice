# twice

**Never correct your coding agent twice.**

You tell Claude Code "no em dashes". Two days later, in another session, you tell it again.
Eventually you add a rule to `CLAUDE.md` and hope it works. Nobody checks whether it does.

twice is a Claude Code plugin that handles both halves on its own:

1. **It notices what you keep repeating.** After every session it reads the conversation on your
   machine and records the moments you pushed back ("no, I said...", "remove that", "why did
   you..."). When the same correction shows up in two different sessions, Claude mentions it at
   the start of your next session.
2. **It tests the fix before keeping it.** Say yes, and Claude writes the rule, replays the
   original request in a throwaway copy of your project 5 times without the rule and 5 times with
   it, and counts how often the mistake comes back. The rule goes into `CLAUDE.md` only if it
   measurably helps.

There are no commands to remember. Install it once.

> **Status: v0.3, early.** Works with Claude Code today.

## Install

In Claude Code:

```text
/plugin install twice --marketplace ShubhamGajjar/twice
```

You need Python 3.10+ on your PATH (nothing to pip install: the plugin runs its own bundled
code) and git for replays.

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

## How it works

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

## Why this matters

Plenty of tools turn corrections into rules: Claude Code's own auto memory, Agent.md, Blume,
claude-mem. None of them check whether a rule works once it's written.

- A study of 5,000+ Claude Code runs found rule files help mostly by priming context, not
  through their specific instructions ([arXiv 2604.11088](https://arxiv.org/html/2604.11088)).
- Instruction compliance drops as files grow and rules conflict
  ([arXiv 2605.10039](https://arxiv.org/pdf/2605.10039)).

Every rule costs context in every session. twice keeps the ones that earn it.

## Privacy and cost

- Reading and recording happen on your machine. Working files live in `~/.twice` (readable only
  by you), with secrets and email addresses redacted before anything is stored.
- Replays run Claude Code on your account, **only after you say yes**, with a spending cap per
  run (`--max-budget-usd`, $1 by default).
- The optional `twice judge` command sends redacted messages to the Anthropic API, after you
  confirm. The plugin never uses it; Claude judges inside your own session instead.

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

Two limits, found by probing Claude Code 2.1.332 directly ([details](docs/design.md#replay-isolation-what-was-measured)):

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
[`signals.py`](src/twice/signals.py), plus strong signals like interrupting the agent or
rejecting a tool call). To measure them on your own sessions, `twice label` asks you about a
sample of messages and `twice score` reports precision and estimated recall with 95% intervals.
`twice judge` asks Claude through the API to confirm each one, and `twice score` measures the
judge against your labels too.

## Roadmap

- [x] **v0.1:** find corrections in Claude Code logs, group repeats, measure the detection
- [x] **v0.2:** replay a correction with and without a rule; mistake rates and significance
- [x] **v0.3:** automatic: a plugin with hooks and a skill, so nothing has to be run by hand
- [ ] **Verdicts:** a hook variant, pruning rules that never fire, the token cost of
  always-loaded rules, and an LLM-judged check for mistakes a regex can't see
- [ ] **More agents:** a Codex adapter first
- [ ] **CI:** a GitHub Action that re-tests rules on pull requests touching `CLAUDE.md`
- [ ] **Lesson packs:** shareable rules that ship with their evidence

The full plan is in [docs/design.md](docs/design.md).

## Contributing

Good first contributions: an adapter for another agent, signal rules for another language, and
false positives or misses you found, written as synthetic test cases. See
[CONTRIBUTING.md](CONTRIBUTING.md). Never include real session data in an issue or pull request.

## License

MIT. Built with [Claude Code](https://claude.com/claude-code).
