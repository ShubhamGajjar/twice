"""Mining and reporting without printing, shared by the command line and the hooks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from twice import store
from twice.cluster import Lesson, build_lessons
from twice.mine import mine
from twice.model import Turn
from twice.report import build_report
from twice.signals import DEFAULT_THRESHOLD
from twice.sources import claude_code


def mine_into(
    workdir: Path,
    root: Path,
    threshold: float = DEFAULT_THRESHOLD,
    project: str | None = None,
    since: str | None = None,
) -> tuple[list[Turn], dict, int]:
    """Mine every session under `root` into `workdir`. Returns (turns, meta, unreadable files)."""
    sessions = []
    skipped = 0
    for path in claude_code.discover(root):
        try:
            session = claude_code.load_session(path)
        except OSError:
            skipped += 1
            continue
        if session is None:
            continue
        if project and project.lower() not in session.project.lower():
            continue
        if since and session.ended[:10] < since:
            continue
        sessions.append(session)
    turns = mine(sessions, threshold)
    latest = max(sessions, key=lambda s: s.ended, default=None)
    meta = {
        "mined_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": claude_code.SOURCE,
        "root": str(root),
        "sessions": len(sessions),
        "projects": len({s.project for s in sessions}),
        "threshold": threshold,
        "filters": {"project": project, "since": since},
        "latest_model": latest.model if latest else "",
    }
    store.ensure_workdir(workdir)
    store.write_jsonl(workdir / store.TURNS, (t.to_dict() for t in turns))
    store.write_json(workdir / store.META, meta)
    return turns, meta, skipped


@dataclass
class ReportResult:
    lessons: list[Lesson]
    data: dict
    judged: int
    flagged: int

    @property
    def complete(self) -> bool:
        return bool(self.flagged) and self.judged >= self.flagged


def ok_judgments(workdir: Path) -> dict[str, dict]:
    rows = store.latest_by_id(store.read_jsonl(workdir / store.JUDGMENTS))
    return {i: r for i, r in rows.items() if r.get("status") == "ok"}


def write_report(workdir: Path, turns: list[Turn], meta: dict, top: int = 10) -> ReportResult:
    flagged_ids = {t.id for t in turns if t.is_candidate}
    judgments = {i: j for i, j in ok_judgments(workdir).items() if i in flagged_ids}
    complete = bool(flagged_ids) and flagged_ids <= judgments.keys()
    lessons = build_lessons(turns, judgments if complete else None)
    md, data = build_report(turns, lessons, meta, "Claude judgments" if complete else "text similarity", top)
    store.ensure_workdir(workdir)
    store.write_text_atomic(workdir / store.REPORT_MD, md)
    store.write_json(workdir / store.REPORT_JSON, data)
    return ReportResult(lessons=lessons, data=data, judged=len(judgments), flagged=len(flagged_ids))
