---
name: twice
description: Turn a correction the user keeps repeating into a rule that is tested before it goes into CLAUDE.md. Use when a [twice] note at the start of the session lists repeated corrections and the user wants to act on one, when the user asks what they keep correcting you about, or asks whether a CLAUDE.md rule actually works ("test this rule", "do my rules work", "re-test my rules").
---

# twice: tested rules for repeated corrections

twice keeps a record of the moments the user corrected you in past Claude Code sessions; its hooks update the record whenever a session ends. This skill turns one repeated correction into a rule, checks that the rule prevents the mistake by replaying the original request with and without it, and only then adds it to CLAUDE.md.

**Running twice:** use `twice` if it is on PATH. Otherwise run `bash "<this skill's base directory>/../../scripts/twice"` with the same arguments. Below, `twice` means whichever works.

## 1. Look at what repeats

`twice pending --json` lists repeated corrections with `sessions`, `examples`, `latest_turn`, `turn_ids` and `cost` (what your replies to those corrections took: `seconds`, `calls`, `tokens`, and how many of the tokens were `cached_tokens`). They come from text matching, so judge each one yourself: a real correction pushes back on something you did ("no, I said...", "remove that", "why did you..."). A new request is not a correction.

If the user doesn't want to act on one, run `twice dismiss --turns <turn_ids...>` so it isn't raised again.

## 2. Propose, then wait for a yes

In a few lines, tell the user:

- **what it has cost so far:** the time and tokens from `cost`, as a rough figure ("about 6 minutes and 2M tokens, mostly cached context, across 3 corrections"). A one-line rule adds about 20 tokens to every request, so a rule that works is far cheaper than the redos it prevents.
- **the rule:** one imperative sentence that would have prevented the mistake, for example "Never use em dashes in user-facing text."
- **the check:** how a replay will detect the mistake
- **the test:** 5 runs without the rule and 5 with it, which model, and the spending cap (default $1 per run, so at most $10). If `ollama list` shows a local coding model, offer to run the test on it for free with `--model ollama/<model>`, noting that a local model may behave differently from the one they use.

Ask once. Never start a replay without a yes: it runs Claude Code sessions on the user's account.

Pick the check that sees the mistake most directly:

| The mistake is about | Check |
|---|---|
| text you write: words, characters, style | `{"type": "diff_regex", "pattern": "..."}` |
| something you claim | `{"type": "output_regex", "pattern": "..."}` |
| touching files you shouldn't | `{"type": "changed_files", "globs": ["tests/*"]}` |
| running commands you shouldn't (blocked calls still count) | `{"type": "tool_call", "tool": "Bash", "pattern": "git push"}` |
| breaking something a command can test | `{"type": "command", "run": "npm test --silent"}` |

Patterns are Python regular expressions. In JSON, write non-ASCII characters as escapes; an em dash is `\u2014`.

## 3. Create the case and run it

```bash
twice case new --turn <latest_turn> --rule "<the rule>" --check '<check as JSON>' --id <short-name>
twice replay <short-name> --yes
```

`case new` fills in the original request, repository and commit from the log. If it reports a problem (the folder is not a git repository, or there is no commit before that moment), tell the user the case can't be replayed as is. If the mistake depended on earlier conversation, pass `--prompt` with that context added to the request.

`replay` runs 5 trials of `none` (no rule) and `file` (rule in the project's CLAUDE.md, or AGENTS.md / GEMINI.md for other agents) in throwaway copies kept in a folder Claude Code trusts. If it says no trusted folder is available, show the user the one-line fix it prints, or rerun with `--variants none,system`. Add `--model` to test with the model the user works with; otherwise their Claude Code default is used.

A correction can come from Codex, Antigravity CLI (`agy`, which replaced Gemini CLI) or OpenCode too (the `examples` don't say which; `twice case show <id>` shows the case's `agent`). The replay then uses that agent unless you pass `--agent claude-code`. If the rule belongs in that agent's file rather than CLAUDE.md, say so when you report.

## 4. Report, then apply on a yes

Quote the result table (mistakes out of runs for each variant, and the cost) and say what it means:

- **the rule helps:** offer to add the rule to the project's CLAUDE.md under a "Rules" heading, and add it on a yes.
- **the mistake didn't come back even without the rule:** the rule isn't needed right now; suggest dismissing it.
- **no sign the rule helps:** suggest enforcing it with a hook instead of prose, or rewording it and testing again.
- **not enough runs to be sure:** offer more trials with `--trials 10`.

## Re-testing after a model change

If the [twice] note says the model changed, offer to re-run `twice replay` on the existing cases (`twice case list`) and report any rule whose result changed.
