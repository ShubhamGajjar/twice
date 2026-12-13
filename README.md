# twice

**Never correct your coding agent twice.**

You tell Claude Code "no em dashes". Two days later, in a new session, you tell it again, and it
redoes the work again. twice is a Claude Code plugin that notices the corrections you repeat,
tests a rule that would prevent them, and keeps the rule only if it works. There are no commands
to run.

<p align="center">
  <img alt="twice in 25 seconds: you tell Claude 'no em dashes' in two sessions, twice notices the repeat, replays the request 5 times without a rule and 5 times with it, and adds the rule to CLAUDE.md because mistakes dropped from 4 of 5 to 0 of 5." src="docs/images/twice.gif" width="100%">
</p>

## Install

```text
/plugin install twice --marketplace ShubhamGajjar/twice
```

You need Python 3.10+ and git; there is nothing to pip install. twice is early (v0.5). It reads
corrections from **Claude Code, Codex, Antigravity CLI (`agy`) and OpenCode**, and runs on its
own inside Claude Code. Other agents use [the command line](docs/usage.md#other-agents-and-local-models).

## What it saves

A repeated correction costs a redo. In the author's own history (46 Claude Code sessions on
Opus 5.5), Claude's reply to a correction took a median of about a minute and **$0.45 at API
prices**, most of it spent re-reading the conversation. The average was $2, because some redos
run long. On a subscription, the same tokens come out of your usage limits.

A one-line rule adds about 20 tokens to each request: **under a tenth of a cent per session**.
A rule that works pays for itself the first time it prevents a mistake. A rule that doesn't is
pure cost, and long rule files are followed less reliably
([arXiv 2605.10039](https://arxiv.org/pdf/2605.10039)). So twice tests each rule before it goes
in, and `twice pending` shows what each repeated correction has cost you so far
([how this is measured](docs/design.md#what-a-correction-costs)).

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
    <img alt="How twice works: you correct Claude in two sessions, twice notices the repeat, Claude replays your request with and without a rule, and the rule is kept only if mistakes drop." src="docs/images/how-it-works-light.svg" width="100%">
  </picture>
</p>

1. **After every session**, a hook reads your agents' logs on your machine and records the
   moments you pushed back ("no, I said...", "remove that", "why did you...").
2. **When a correction shows up in two sessions**, twice passes Claude a short note as your next
   session starts. You don't see the note itself. Claude brings it up at a natural moment, only
   if it reads as a real correction, and only once.
3. **Say yes**, and Claude writes a rule, then replays your original request in a throwaway copy
   of the project 5 times without the rule and 5 times with it. It tells you the spending cap
   first ($1 per run by default), or runs it free on a local model through Ollama.
4. **The rule goes into `CLAUDE.md` only if the mistakes drop.** If they don't, Claude suggests
   enforcing it with a hook instead.

When your model changes, Claude offers to re-test your rules.

### Is it working?

Most of the time twice stays quiet, and that's expected. It speaks up only when a correction has
come back within the last 21 days and hasn't been raised before, so weeks can pass without a
word. To see what it has found so far, ask Claude "what do I keep correcting you about?", or run
`twice pending` if you've installed [the command line](docs/usage.md#using-it-from-the-command-line).

## Privacy

Logs are read and stored on your machine, in `~/.twice` (readable only by you), with secrets and
email addresses redacted. The plugin sends nothing anywhere. Replays run on your own account,
or on a local model, and only after you say yes.

## More

- [Using twice](docs/usage.md): example output, how replays work, and every step from the command line
- [Design](docs/design.md): the evidence, how replays are isolated, and how detection accuracy is measured
- **Next:** pruning rules that never fire, a hook variant, more agents (Cursor, Aider), and a
  GitHub Action that re-tests rules on pull requests
- **Contributing:** adapters for other agents, signal rules for other languages, and synthetic
  test cases for misses. See [CONTRIBUTING.md](CONTRIBUTING.md), and never include real session data.

MIT licensed. Built with [Claude Code](https://claude.com/claude-code).
