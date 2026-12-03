"""Command line: twice sources | mine | label | judge | score | report | case | replay | results | doctor |
pending | dismiss | hook."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from twice import __version__, auto, pipeline, sources, store
from twice.cases import list_cases, load_case, save_case, scaffold
from twice.label import pick_sample, run_labeling
from twice.model import Cost
from twice.score import format_scores, judge_agreement, miner_metrics, threshold_sweep
from twice.signals import DEFAULT_THRESHOLD

REPLAYS = "replays.jsonl"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    workdir = Path(args.workdir).expanduser() if args.workdir else store.default_workdir()
    handler = {
        "sources": cmd_sources,
        "mine": cmd_mine,
        "label": cmd_label,
        "judge": cmd_judge,
        "score": cmd_score,
        "report": cmd_report,
        "case": cmd_case,
        "replay": cmd_replay,
        "results": cmd_results,
        "doctor": cmd_doctor,
        "pending": cmd_pending,
        "dismiss": cmd_dismiss,
        "hook": cmd_hook,
    }[args.command]
    try:
        return handler(args, workdir)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workdir", help="where twice keeps its files (default ~/.twice or $TWICE_HOME)")

    parser = argparse.ArgumentParser(
        prog="twice",
        description="Find the corrections you keep giving your coding agent, and measure them.",
    )
    parser.add_argument("--version", action="version", version=f"twice {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    where = argparse.ArgumentParser(add_help=False)
    where.add_argument("--source", action="append", choices=sorted(sources.ADAPTERS),
                       help="only this agent (repeatable; default: every agent with sessions)")
    where.add_argument("--claude-dir", type=Path, help="Claude Code projects folder (default ~/.claude/projects)")
    where.add_argument("--codex-dir", type=Path, help="Codex home (default ~/.codex or $CODEX_HOME)")
    where.add_argument("--antigravity-dir", type=Path, help="Antigravity folder holding antigravity-cli/ (default ~/.gemini)")
    where.add_argument("--gemini-dir", type=Path, help="Gemini CLI folder, for its older logs (default ~/.gemini)")
    where.add_argument("--opencode-dir", type=Path, help="OpenCode data folder (default ~/.local/share/opencode)")

    p = sub.add_parser("sources", parents=[common, where], help="list the agent session logs twice can read")

    p = sub.add_parser("mine", parents=[common, where], help="find corrections in your sessions and group them into lessons")
    p.add_argument("--project", help="only sessions whose working directory contains this text")
    p.add_argument("--since", help="only sessions active on or after this date (YYYY-MM-DD)")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD, help=f"score needed to flag a message (default {DEFAULT_THRESHOLD})")
    p.add_argument("--top", type=int, default=10, help="lessons to show (default 10)")

    p = sub.add_parser("label", parents=[common], help="hand-label a sample so the flags can be measured")
    p.add_argument("--n", type=int, default=40, help="messages to label this round (default 40)")
    p.add_argument("--unflagged-share", type=float, default=0.3, help="share drawn from unflagged messages (default 0.3)")
    p.add_argument("--seed", type=int, default=None, help="random seed for a repeatable sample")

    p = sub.add_parser("judge", parents=[common], help="ask Claude to confirm each flag and write its lesson (optional)")
    p.add_argument("--model", default=None, help="Claude model id (default claude-opus-5-5)")
    p.add_argument("--effort", choices=["low", "medium", "high"], default="low", help="model effort (default low)")
    p.add_argument("--max-calls", type=int, default=100, help="most API calls in this run (default 100)")
    p.add_argument("--yes", action="store_true", help="don't ask for confirmation")

    sub.add_parser("score", parents=[common], help="measure the flags (and the judge) against your labels")

    p = sub.add_parser("report", parents=[common], help="rebuild the report from saved results")
    p.add_argument("--top", type=int, default=10, help="lessons to show (default 10)")

    p = sub.add_parser("case", help="turn a correction into a replayable test case")
    case_sub = p.add_subparsers(dest="case_command", required=True)
    c = case_sub.add_parser("new", parents=[common], help="create a case from a lesson or a turn")
    pick = c.add_mutually_exclusive_group(required=True)
    pick.add_argument("--lesson", type=int, help="lesson number from the latest report")
    pick.add_argument("--turn", help="turn id (listed in report.json)")
    c.add_argument("--rule", help="the rule to test (default: Claude's or your lesson text, if any)")
    c.add_argument("--id", dest="case_id", help="case name (default: made from the rule)")
    c.add_argument("--check", action="append", default=[], help="a check as a JSON object; repeatable")
    c.add_argument("--prompt", help="replace the prompt taken from the log (to add context)")
    case_sub.add_parser("list", parents=[common], help="list cases and whether they are ready")
    c = case_sub.add_parser("show", parents=[common], help="show one case and what it still needs")
    c.add_argument("case_id")

    p = sub.add_parser("replay", parents=[common], help="replay cases with and without their rule")
    p.add_argument("cases", nargs="*", help="case ids (default: every ready case)")
    p.add_argument("--variants", default="none,file", help="comma-separated: none, file, system (default none,file)")
    p.add_argument("--trials", type=int, default=5, help="runs per variant (default 5)")
    p.add_argument("--agent", choices=["claude-code", "codex", "opencode", "antigravity", "agy", "gemini"],
                   help="agent to replay with (default: the one the correction came from; gemini means agy)")
    p.add_argument("--model", help="the agent's model; ollama/<model> runs a local model for free (default: the agent's default)")
    p.add_argument("--max-budget-usd", type=float, default=1.0, help="spending cap per Claude Code run in USD (default 1.0)")
    p.add_argument("--timeout", type=int, default=900, help="seconds per run (default 900)")
    p.add_argument("--replay-root", type=Path, help="folder for replay copies (default <workdir>/replays)")
    p.add_argument("--keep", action="store_true", help="keep the copies for inspection")
    p.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    p.add_argument("--dry-run", action="store_true", help="prepare one copy and print the command, without running the agent")

    p = sub.add_parser("results", parents=[common], help="summarize replay results")
    p.add_argument("cases", nargs="*", help="case ids (default: all)")

    p = sub.add_parser("doctor", parents=[common], help="check that replays will run as intended")
    p.add_argument("--replay-root", type=Path, help="folder for replay copies (default <workdir>/replays)")
    p.add_argument("--probe", action="store_true", help="also run one short Claude Code call to confirm CLAUDE.md delivery")
    p.add_argument("--model", help="model for the probe (default: your Claude Code default)")

    p = sub.add_parser("pending", parents=[common], help="repeated corrections you haven't dismissed")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--all", action="store_true", help="include older ones too (default: the last 21 days)")
    p.add_argument("--cwd", help="rank corrections from this folder first (default: the current folder)")

    p = sub.add_parser("dismiss", parents=[common], help="stop raising a repeated correction")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--turns", nargs="+", help="turn ids (from `twice pending --json`)")
    which.add_argument("--lesson", type=int, help="lesson number from the latest report")

    p = sub.add_parser("hook", parents=[common], help="entry point for the Claude Code plugin hooks")
    p.add_argument("event", choices=["session-start", "session-end"])
    return parser


def _roots(args) -> dict[str, Path]:
    """Folders to read: the ones given on the command line (only those), or every agent's default."""
    given = {
        "claude-code": args.claude_dir, "codex": args.codex_dir, "antigravity": args.antigravity_dir,
        "gemini": args.gemini_dir, "opencode": args.opencode_dir,
    }
    roots = {name: Path(folder).expanduser() for name, folder in given.items() if folder} or sources.default_roots()
    if args.source:
        roots = {name: root for name, root in roots.items() if name in args.source}
    return roots


def cmd_sources(args, workdir: Path) -> int:
    roots = _roots(args)
    available = sources.found(roots)
    for name, root in roots.items():
        label = sources.ADAPTERS[name].LABEL
        paths = available.get(name)
        if not paths:
            print(f"{label:<16} nothing in {_tilde(root)}")
            continue
        size = sum(p.stat().st_size for p in paths)
        what = {"opencode": "database", "antigravity": "conversation"}.get(name, "session file")
        print(f"{label:<16} {len(paths)} {what}{'s' if len(paths) != 1 else ''} in {_tilde(root)} ({size / 1e6:.0f} MB)")
    return 0 if available else 1


def cmd_mine(args, workdir: Path) -> int:
    roots = _roots(args)
    if not sources.found(roots):
        where = ", ".join(_tilde(r) for r in roots.values()) or "(no folders)"
        print(f"No agent sessions found in {where}. Use --claude-dir, --codex-dir, --antigravity-dir, --opencode-dir or --gemini-dir.")
        return 1
    with store.lock(workdir):
        turns, meta, skipped = pipeline.mine_into(workdir, roots, args.threshold, args.project, args.since)
    if skipped:
        print(f"Skipped {skipped} unreadable files.")
    return _write_report(workdir, turns, meta, args.top)


def cmd_label(args, workdir: Path) -> int:
    turns = _need_turns(workdir)
    if turns is None:
        return 1
    threshold = store.read_json(workdir / store.META).get("threshold", DEFAULT_THRESHOLD)
    labels_path = workdir / store.LABELS
    labeled = set(store.latest_by_id(store.read_jsonl(labels_path)))
    sample = pick_sample(turns, labeled, args.n, args.unflagged_share, args.seed)
    if not sample:
        print("Nothing left to label.")
        return 0
    written = run_labeling(sample, labels_path, threshold)
    total = len(store.latest_by_id(store.read_jsonl(labels_path)))
    print(f"Saved {written} labels ({total} in total). Run `twice score` to see how the flags hold up.")
    return 0


def cmd_judge(args, workdir: Path) -> int:
    from twice.llm import DEFAULT_MODEL, Judge, LLMUnavailable, run_judgments

    turns = _need_turns(workdir)
    if turns is None:
        return 1
    model = args.model or DEFAULT_MODEL
    labels = store.latest_by_id(store.read_jsonl(workdir / store.LABELS))
    judged = pipeline.ok_judgments(workdir)
    # Labeled messages go first so the judge can be validated against you early.
    labeled_first = [t for t in turns if t.id in labels]
    flagged = sorted((t for t in turns if t.is_candidate and t.id not in labels), key=lambda t: -t.score)
    queue = [t for t in labeled_first + flagged if t.id not in judged][: args.max_calls]
    if not queue:
        print("Nothing left to judge.")
        return 0
    print(f"About to send {len(queue)} redacted messages to {model} (effort {args.effort}) through the Anthropic API.")
    if not args.yes and input("Continue? [y/N] ").strip().lower() != "y":
        print("Cancelled.")
        return 1
    try:
        judge = Judge(model=model, effort=args.effort)
    except LLMUnavailable as exc:
        print(exc)
        return 1
    done, problem = run_judgments(queue, judge, workdir / store.JUDGMENTS)
    print(f"Judged {done} message(s).")
    if problem:
        print(problem)
        return 1
    meta = store.read_json(workdir / store.META)
    return _write_report(workdir, turns, meta, 10)


def cmd_score(args, workdir: Path) -> int:
    turns = _need_turns(workdir)
    if turns is None:
        return 1
    threshold = store.read_json(workdir / store.META).get("threshold", DEFAULT_THRESHOLD)
    labels = store.latest_by_id(store.read_jsonl(workdir / store.LABELS))
    metrics = miner_metrics(turns, labels, threshold)
    sweep = threshold_sweep(turns, labels, threshold)
    agreement = judge_agreement(labels, pipeline.ok_judgments(workdir))
    print(format_scores(metrics, sweep, agreement))
    return 0


def cmd_report(args, workdir: Path) -> int:
    turns = _need_turns(workdir)
    if turns is None:
        return 1
    return _write_report(workdir, turns, store.read_json(workdir / store.META), args.top)


def _write_report(workdir: Path, turns: list, meta: dict, top: int) -> int:
    result = pipeline.write_report(workdir, turns, meta, top)
    lessons, data = result.lessons, result.data

    print(
        f"Read {meta.get('sessions', 0)} sessions from {meta.get('projects', 0)} projects: "
        f"{data['messages']} messages after the agent acted, {data['flagged']} flagged as corrections."
    )
    if result.judged and not result.complete:
        print(f"{result.judged} of {result.flagged} flagged messages judged; run `twice judge` to finish, then lessons use Claude's wording.")
    if lessons:
        print("Top lessons (most sessions first):")
        for i, lesson in enumerate(lessons[: min(top, 5)], 1):
            noun = "session" if lesson.sessions == 1 else "sessions"
            print(f"  {i}. [{lesson.sessions} {noun}, {lesson.count}x] {_short(lesson.label)}")
    print(f"Full report: {_tilde(workdir / store.REPORT_MD)}")
    print("Next: `twice label` to check the flags by hand, then `twice score`.")
    if lessons:
        print("Or test a lesson: `twice case new --lesson 1`, add a check, then `twice replay`.")
    return 0


def cmd_case(args, workdir: Path) -> int:
    if args.case_command == "list":
        cases = list_cases(workdir)
        if not cases:
            print("No cases yet. Create one with `twice case new --lesson 1`.")
            return 0
        runs = Counter(r.get("case_id") for r in store.read_jsonl(workdir / REPLAYS))
        for case in cases:
            problems = case.problems()
            state = "ready" if not problems else f"needs {len(problems)} fix(es)"
            print(f"  {case.id:<40} {state:<16} {runs.get(case.id, 0):>3} runs  rule: {_short(case.rule, 60)}")
        return 0
    if args.case_command == "show":
        try:
            case = load_case(workdir, args.case_id)
        except FileNotFoundError as exc:
            print(exc)
            return 1
        data = case.to_dict()
        data.pop("_help", None)
        print(json.dumps(data, indent=2, ensure_ascii=False))
        _print_problems(case)
        return 0
    return _case_new(args, workdir)


def _case_new(args, workdir: Path) -> int:
    turns = _need_turns(workdir)
    if turns is None:
        return 1
    by_id = {t.id: t for t in turns}
    if args.lesson is not None:
        lessons = store.read_json(workdir / store.REPORT_JSON).get("lessons", [])
        if not 1 <= args.lesson <= len(lessons):
            print(f"No lesson {args.lesson}; the latest report has {len(lessons)}.")
            return 1
        members = [by_id[i] for i in lessons[args.lesson - 1]["turn_ids"] if i in by_id]
        if not members:
            print("That lesson's messages are no longer in the mined set; run `twice mine` again.")
            return 1
        turn = max(members, key=lambda t: t.timestamp)  # the most recent time you made this correction
    else:
        turn = by_id.get(args.turn)
        if turn is None:
            print(f"No turn {args.turn!r} in the mined set.")
            return 1
    judgment = pipeline.ok_judgments(workdir).get(turn.id, {})
    label = store.latest_by_id(store.read_jsonl(workdir / store.LABELS)).get(turn.id, {})
    rule = args.rule or judgment.get("lesson") or label.get("lesson") or ""
    roots = pipeline.roots_from_meta(store.read_json(workdir / store.META))
    case = scaffold(turn, roots, rule, workdir, args.case_id)
    if args.prompt:
        case.prompt = args.prompt
    for raw in args.check:
        try:
            check = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"--check is not valid JSON ({exc}): {raw}")
            return 1
        if not isinstance(check, dict):
            print(f"--check must be a JSON object: {raw}")
            return 1
        case.checks.append(check)
    path = save_case(workdir, case)
    print(f"Created {_tilde(path)}")
    print(f"  correction: {_short(case.correction, 90)}")
    print(f"  prompt:     {_short(case.prompt, 90)}")
    print(f"  repo:       {case.repo or '(not found)'} @ {case.commit[:10] or '(no commit)'}")
    _print_problems(case)
    if case.problems():
        print("Edit the file (check examples are in its _help section), then run `twice replay " + case.id + "`.")
    else:
        print(f"Next: twice replay {case.id}")
    return 0


def _print_problems(case) -> None:
    problems = case.problems()
    if problems:
        print("Still needed:")
        for problem in problems:
            print(f"  - {problem}")
    else:
        print("Ready to replay.")


def cmd_replay(args, workdir: Path) -> int:
    from twice.agent import pick_replay_root, trusted
    from twice.replay import VARIANTS, apply_variant, format_summary, prepare_copy, run_trial, snapshot, summarize, variant_name
    from twice.runners import make_agent

    variants = [variant_name(v.strip()) for v in args.variants.split(",") if v.strip()]
    unknown = [v for v in variants if v not in VARIANTS]
    if unknown or not variants:
        print(f"Unknown variant(s): {', '.join(unknown) or '(none given)'}. Choose from: {', '.join(VARIANTS)}.")
        return 1
    try:
        cases = [load_case(workdir, cid) for cid in args.cases] if args.cases else [c for c in list_cases(workdir) if not c.problems()]
    except FileNotFoundError as exc:
        print(exc)
        return 1
    if not cases:
        print("No ready cases. Create one with `twice case new --lesson 1`, add a check, then rerun.")
        return 1
    for case in cases:
        if case.problems():
            print(f"Case {case.id} is not ready:")
            _print_problems(case)
            return 1
    agents = {}
    for case in cases:
        name = args.agent or case.agent or "claude-code"
        if name not in agents:
            agents[name] = make_agent(name, model=args.model, max_budget_usd=args.max_budget_usd, timeout=args.timeout)
    for agent in agents.values():
        problem = agent.problem()
        if problem:
            print(f"Can't replay with {agent.label}: {problem}.")
            return 1
        if "system" in variants and not agent.supports_system:
            print(f"{agent.label} has no option to add to its system prompt; use --variants none,file.")
            return 1

    default_root = workdir / "replays"
    needs_trust = "file" in variants and any(a.needs_trust for a in agents.values())
    picked = False
    if args.replay_root:
        root = Path(args.replay_root).expanduser()
        if needs_trust and trusted(root) is not True:
            print(_trust_help(root))
            return 1
        state = auto.load_state(workdir)  # so sessions in these copies are never mined as yours
        state["replay_roots"] = sorted({*state.get("replay_roots", []), str(root.resolve())})
        auto.save_state(workdir, state)
    elif needs_trust:
        root = pick_replay_root(default_root, [c.repo for c in cases])
        if root is None:
            print(_trust_help(default_root))
            return 1
        picked = root != default_root
    else:
        root = default_root

    root.mkdir(parents=True, exist_ok=True)
    if picked:
        print(f"Replay copies go in {root}, inside a folder Claude Code trusts, and are deleted after each run.")

    def agent_for(case):
        return agents[args.agent or case.agent or "claude-code"]

    if args.dry_run:
        case = cases[0]
        agent = agent_for(case)
        variant = variants[-1]
        copy = prepare_copy(case, root, f"{case.id}-dryrun")
        rule = apply_variant(copy, case, variant, agent)
        snapshot(copy)
        cwd = copy / case.subdir if case.subdir else copy
        print(f"Copy:    {copy}{' (kept)' if args.keep else ''}")
        print(f"Runs in: {cwd}")
        print(f"Agent:   {agent.label}, {agent.model or 'its default model'}")
        print(f"Variant: {variant} ({VARIANTS[variant]})")
        print(f"Command: {shlex.join(agent.preview(cwd, rule, case.tools))}")
        print(f"Prompt: {_short(case.prompt, 200)}")
        if not args.keep:
            shutil.rmtree(copy, ignore_errors=True)
        return 0

    total = len(cases) * len(variants) * args.trials
    names = " and ".join(sorted({a.label for a in agents.values()}))
    model = args.model or "the default model"
    if all(a.local for a in agents.values()):
        cost = f"on {model} through Ollama, which costs nothing"
    elif all(a.name == "claude-code" for a in agents.values()):
        cost = f"with {model}, each capped at ${args.max_budget_usd:g} (worst case ${total * args.max_budget_usd:.2f})"
    else:
        cost = f"with {model} on your {names} account (only Claude Code runs can be capped in dollars)"
    print(f"About to run {total} {names} sessions ({len(cases)} case(s) x {len(variants)} variants x {args.trials} trials) {cost}.")
    if not args.yes and input("Continue? [y/N] ").strip().lower() != "y":
        print("Cancelled.")
        return 1
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    transcripts = workdir / "transcripts" / run_id
    for case in cases:
        agent = agent_for(case)
        # Variants alternate within each trial so drift over time hits every variant alike.
        for trial in range(1, args.trials + 1):
            for variant in variants:
                row = run_trial(case, variant, trial, agent, root, run_id, transcripts, args.keep)
                store.append_jsonl(workdir / REPLAYS, row)
                outcome = {True: "MISTAKE", False: "clean"}.get(row.get("mistake"), f"error: {row.get('error', '')[:80]}")
                cost = f"  ${row['cost_usd']:.3f}" if isinstance(row.get("cost_usd"), (int, float)) else ""
                print(f"  {case.id} {variant:<7} #{trial}: {outcome}{cost}")
                if row.get("mcp_servers"):
                    print("  warning: MCP servers were loaded in this run; replays should run without them.")
    ids = {c.id for c in cases}
    if "claude-code" in agents and not agents["claude-code"].local:
        state = auto.load_state(workdir)
        state["rules_tested_with"] = store.read_json(workdir / store.META).get("latest_model") or state.get("rules_tested_with")
        auto.save_state(workdir, state)
    if picked and root.is_dir() and not any(root.iterdir()):
        root.rmdir()
    print()
    print(format_summary(summarize([r for r in store.read_jsonl(workdir / REPLAYS) if r.get("case_id") in ids])))
    print(f"Transcripts: {_tilde(transcripts)}")
    return 0


def cmd_results(args, workdir: Path) -> int:
    from twice.replay import format_summary, summarize

    rows = store.read_jsonl(workdir / REPLAYS)
    if args.cases:
        rows = [r for r in rows if r.get("case_id") in set(args.cases)]
    print(format_summary(summarize(rows)))
    return 0


def cmd_doctor(args, workdir: Path) -> int:
    from twice.agent import pick_replay_root, trusted

    good = True
    exe = shutil.which("claude")
    if exe:
        version = subprocess.run([exe, "--version"], check=False, capture_output=True, text=True).stdout.strip()
        print(f"ok    claude found: {version}")
    else:
        print("fail  `claude` is not on PATH")
        good = False
    cases = list_cases(workdir)
    default_root = workdir / "replays"
    if args.replay_root:
        root = Path(args.replay_root).expanduser()
        root = root if trusted(root) else None
    else:
        root = pick_replay_root(default_root, [c.repo for c in cases])
    if root:
        print(f"ok    replay copies will go in a folder Claude Code trusts: {root}")
    else:
        target = Path(args.replay_root).expanduser() if args.replay_root else default_root
        print(f"fail  no trusted folder for replay copies, so the file variant can't load its rule in Claude Code: {target}")
        print(_indent(_trust_help(target)))
        good = False
    ready = [c for c in cases if not c.problems()]
    print(f"{'ok' if ready else 'note':<5} {len(ready)} of {len(cases)} case(s) ready to replay")
    if args.probe and exe and root:
        root.mkdir(parents=True, exist_ok=True)
        good = _probe(exe, root, args.model) and good
    return 0 if good else 1


def _probe(exe: str, root: Path, model: str | None) -> bool:
    folder = Path(tempfile.mkdtemp(prefix="doctor-", dir=root))
    try:
        subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
        (folder / "CLAUDE.md").write_text("# Probe\n\n- Marker: CANARY-TWICE-PROBE\n", encoding="utf-8")
        cmd = [exe, "-p", "--tools", "", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "project"]
        if model:
            cmd += ["--model", model]
        question = "Without using any tools, list every string beginning with CANARY- in your context, or reply NONE."
        out = subprocess.run(cmd, check=False, input=question, cwd=folder, capture_output=True, text=True, timeout=300).stdout
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"fail  probe could not run: {exc}")
        return False
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if "CANARY-TWICE-PROBE" in out:
        print("ok    probe: a CLAUDE.md in the replay folder reaches the agent")
        return True
    print("fail  probe: the agent did not see the replay folder's CLAUDE.md")
    return False


def _trust_help(root: Path) -> str:
    return (
        f"Claude Code only loads a project's CLAUDE.md in folders you trust, and replay copies live in {root}.\n"
        f"Trust it once: run `cd {shlex.quote(str(root))} && claude`, accept the trust prompt, then type /exit.\n"
        "Or pass --replay-root with a folder inside one you already trust. The 'system' variant works without this."
    )


def _indent(text: str) -> str:
    return "\n".join("      " + line for line in text.splitlines())


def _need_turns(workdir: Path):
    turns = store.load_turns(workdir)
    if not turns:
        print("No mined sessions yet. Run `twice mine` first.")
        return None
    return turns


def _short(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


def _tilde(path: Path) -> str:
    home = str(Path.home())
    s = str(path)
    return "~" + s[len(home):] if s.startswith(home) else s


def cmd_pending(args, workdir: Path) -> int:
    from twice.auto import RECENT_DAYS, pending

    # Asked for directly, list everything not dismissed, including ones the session-start note already raised.
    items = pending(workdir, args.cwd or os.getcwd(), include_surfaced=True, recent_days=None if args.all else RECENT_DAYS)
    if args.json:
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return 0
    if not items:
        print("Nothing pending: no correction has repeated across sessions lately, or each one was already raised.")
        return 0
    for item in items:
        where = " (this project)" if item["this_project"] else ""
        print(f"Lesson {item['lesson']}: {item['sessions']} sessions, {item['count']}x, last {item['last_seen'][:10]}{where}")
        for example in item["examples"][:3]:
            print(f"  > {_short(example, 110)}")
        cost = Cost.from_dict(item.get("cost"))
        if cost.calls:
            print(f"  the agent's replies to it took {cost.describe()}")
        print(f"  latest turn: {item['latest_turn']}")
    return 0


def cmd_dismiss(args, workdir: Path) -> int:
    if args.lesson is not None:
        lessons = store.read_json(workdir / store.REPORT_JSON).get("lessons", [])
        if not 1 <= args.lesson <= len(lessons):
            print(f"No lesson {args.lesson}; the latest report has {len(lessons)}.")
            return 1
        ids = lessons[args.lesson - 1]["turn_ids"]
    else:
        ids = args.turns
    auto.mark(workdir, "dismissed", ids)
    print(f"Dismissed {len(ids)} message(s); twice won't raise them again.")
    return 0


def cmd_hook(args, workdir: Path) -> int:
    """Called by the plugin's hooks. Never fails loudly: a hook must not get in the way of a session."""
    try:
        payload = _hook_input()
        if args.event == "session-end":
            auto.refresh(workdir)
            return 0
        if payload.get("source", "startup") != "startup":
            return 0  # only at the start of a new session, not on resume, clear or compaction
        if auto.is_stale(workdir):
            auto.refresh_in_background()
        note = auto.session_start_note(workdir, payload.get("cwd") or os.getcwd())
        if note:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": note}}))
    # Deliberately silent: a broken hook must never interrupt a session.
    except Exception:  # noqa: BLE001, S110
        pass
    return 0


def _hook_input() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (json.JSONDecodeError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


if __name__ == "__main__":
    sys.exit(main())
