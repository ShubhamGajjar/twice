"""The automatic side of twice: what the Claude Code hooks do.

- When a session ends, mining runs again in the background, so the record is
  always current without anyone running a command.
- When a session starts, twice looks for corrections repeated across sessions
  that it hasn't raised before and hands Claude a short note. Claude decides
  whether they are real and mentions them at a natural moment; the bundled
  skill explains how to turn one into a tested rule.
- If the model you work with changed since your rules were last tested, the
  note says so, because a rule that was needed for one model may not be for
  the next.

Each correction is raised once. State lives in ~/.twice/state.json.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from twice import pipeline, store
from twice.model import Cost
from twice.signals import DEFAULT_THRESHOLD
from twice.sources import claude_code

STATE = "state.json"
RECENT_DAYS = 21  # only raise corrections that came up again recently
MIN_SESSIONS = 2
MINE_EVERY = timedelta(seconds=60)
STALE_AFTER = timedelta(hours=24)


def now() -> datetime:
    return datetime.now(timezone.utc)


def load_state(workdir: Path) -> dict:
    state = store.read_json(workdir / STATE)
    state.setdefault("surfaced", {})
    state.setdefault("dismissed", {})
    return state


def save_state(workdir: Path, state: dict) -> None:
    store.ensure_workdir(workdir)
    store.write_json(workdir / STATE, state)


def mark(workdir: Path, key: str, turn_ids: list[str]) -> int:
    state = load_state(workdir)
    today = now().date().isoformat()
    added = 0
    for turn_id in turn_ids:
        if turn_id not in state[key]:
            state[key][turn_id] = today
            added += 1
    save_state(workdir, state)
    return added


def pending(workdir: Path, cwd: str | None = None, include_surfaced: bool = False, recent_days: int | None = RECENT_DAYS) -> list[dict]:
    """Repeated corrections worth raising, most relevant first."""
    lessons = store.read_json(workdir / store.REPORT_JSON).get("lessons", [])
    turns = {t.id: t for t in store.load_turns(workdir)}
    state = load_state(workdir)
    surfaced, dismissed = set(state["surfaced"]), set(state["dismissed"])
    cutoff = (now() - timedelta(days=recent_days)).date().isoformat() if recent_days else ""
    out = []
    for number, lesson in enumerate(lessons, 1):
        ids = lesson.get("turn_ids", [])
        if lesson.get("sessions", 0) < MIN_SESSIONS or not ids:
            continue
        if 2 * sum(1 for i in ids if i in dismissed) >= len(ids):
            continue  # mostly dismissed already
        if not include_surfaced and not [i for i in ids if i not in surfaced and i not in dismissed]:
            continue  # nothing new since it was last raised
        if cutoff and (lesson.get("last_seen") or "")[:10] < cutoff:
            continue
        here = bool(cwd) and any(_same_place(turns[i].project, cwd) for i in ids if i in turns)
        known = [turns[i] for i in ids if i in turns]
        latest = max(known, key=lambda t: t.timestamp).id if known else ids[-1]
        out.append({
            "lesson": number,
            "label": lesson.get("label", ""),
            "sessions": lesson.get("sessions", 0),
            "count": lesson.get("count", len(ids)),
            "last_seen": lesson.get("last_seen", ""),
            "projects": lesson.get("projects", []),
            "examples": lesson.get("examples", []),
            "turn_ids": ids,
            "latest_turn": latest,
            "this_project": here,
            "cost": lesson.get("cost") or {},
        })
    out.sort(key=lambda d: (d["this_project"], d["sessions"], d["last_seen"]), reverse=True)
    return out


def command_hint() -> str:
    """How Claude should call twice from a Bash tool call in this environment."""
    if shutil.which("twice"):
        return "twice"
    plugin_root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if plugin_root:
        return f'bash "{Path(plugin_root) / "scripts" / "twice"}"'
    return f"{Path(sys.executable).name} -m twice"


def session_start_note(workdir: Path, cwd: str | None, limit: int = 2) -> str | None:
    """The note handed to Claude at the start of a session, or None when there's nothing new."""
    items = pending(workdir, cwd)[:limit]
    parts: list[str] = []
    if items:
        lines = [
            (
                "[twice] The user installed twice, which tracks corrections they give you across Claude Code sessions. "
                "It found corrections repeated in more than one session:"
            )
        ]
        for i, item in enumerate(items, 1):
            examples = " | ".join(f'"{_clip(e, 110)}"' for e in item["examples"][:2])
            where = " (this project)" if item["this_project"] else ""
            cost = Cost.from_dict(item["cost"])
            spent = f"; your replies to it took {cost.describe()}" if cost.calls else ""
            lines.append(f"{i}. {item['sessions']} sessions, last {item['last_seen'][:10]}{where}{spent}: {examples}")
        lines.append(
            "These come from text matching and may include messages that weren't corrections. If one is a real correction "
            "that keeps coming back, tell the user briefly at a natural moment (not in the middle of a task they gave you) "
            "and offer to turn it into a tested rule with the twice skill. If none look real, don't mention them."
        )
        parts.append("\n".join(lines))
        mark(workdir, "surfaced", [i for item in items for i in item["turn_ids"]])
    model_note = _model_change_note(workdir)
    if model_note:
        parts.append(model_note)
    if not parts:
        return None
    parts.append(f"Run twice with: {command_hint()}")
    return "\n\n".join(parts)


def _model_change_note(workdir: Path) -> str | None:
    state = load_state(workdir)
    tested_with = state.get("rules_tested_with")
    current = store.read_json(workdir / store.META).get("latest_model")
    if not tested_with or not current or current == tested_with or state.get("model_nudged") == current:
        return None
    state["model_nudged"] = current
    save_state(workdir, state)
    return (
        f"[twice] The user's rules were last tested with {tested_with}; they now work with {current}. "
        "A rule that was needed before may not be now, and the reverse. At a natural moment, offer to re-test their "
        "existing rules with the twice skill (`twice case list`, then `twice replay`)."
    )


def refresh(workdir: Path, force: bool = False) -> bool:
    """Re-mine sessions if the last run is older than a minute. Returns whether it ran."""
    with store.lock(workdir) as got:
        if not got:
            return False
        state = load_state(workdir)
        last = _parse(state.get("last_mined"))
        if not force and last and now() - last < MINE_EVERY:
            return False
        meta = store.read_json(workdir / store.META)
        filters = meta.get("filters") or {}
        root = Path(meta.get("root") or claude_code.default_root())
        turns, meta, _ = pipeline.mine_into(
            workdir, root, meta.get("threshold", DEFAULT_THRESHOLD), filters.get("project"), filters.get("since")
        )
        pipeline.write_report(workdir, turns, meta)
        state = load_state(workdir)
        state["last_mined"] = now().isoformat(timespec="seconds")
        save_state(workdir, state)
        return True


def is_stale(workdir: Path) -> bool:
    last = _parse(load_state(workdir).get("last_mined"))
    return last is None or now() - last > STALE_AFTER


def refresh_in_background() -> None:
    """Start `twice hook session-end` detached, so a session never waits for mining."""
    try:
        subprocess.Popen(
            [sys.executable, "-m", "twice", "hook", "session-end"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, env=os.environ.copy(),
        )
    except OSError:
        pass


def _same_place(project: str, cwd: str) -> bool:
    if not project or not cwd:
        return False
    a, b = project.rstrip("/"), cwd.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."
