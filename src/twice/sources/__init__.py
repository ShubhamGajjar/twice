"""Adapters that read one coding agent's session logs into `twice.model.Session`s.

Each adapter exposes `SOURCE` (a short name), `LABEL`, `default_root()`, `discover(root)`
(the files that hold sessions) and `load_sessions(path)`. See `claude_code.py` for the
reference adapter.

Sessions that ran inside replay copies are left out, so twice never mines its own replays.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from twice.model import Session
from twice.sources import antigravity, claude_code, codex, gemini, opencode

ADAPTERS = {m.SOURCE: m for m in (claude_code, codex, antigravity, opencode, gemini)}
REPLAY_FOLDER = ".twice-replays"


def default_roots() -> dict[str, Path]:
    return {name: adapter.default_root() for name, adapter in ADAPTERS.items()}


def found(roots: dict[str, Path]) -> dict[str, list[Path]]:
    """The session files each source has under its root, for sources that have any."""
    out = {}
    for name, root in roots.items():
        paths = ADAPTERS[name].discover(Path(root))
        if paths:
            out[name] = paths
    return out


def load(roots: dict[str, Path], replay_roots: list[Path] = ()) -> tuple[list[Session], Counter, int]:
    """Every session under `roots`. Returns (sessions, sessions per source, unreadable files)."""
    sessions: list[Session] = []
    counts: Counter = Counter()
    skipped = 0
    for name, paths in found(roots).items():
        for path in paths:
            try:
                loaded = ADAPTERS[name].load_sessions(path)
            except OSError:
                skipped += 1
                continue
            for session in loaded:
                if is_replay(session.project, replay_roots):
                    continue
                sessions.append(session)
                counts[name] += 1
    return sessions, counts, skipped


def find_session(source: str, root: Path, session_id: str) -> Session | None:
    adapter = ADAPTERS.get(source or claude_code.SOURCE)
    if adapter is None:
        return None
    if adapter is claude_code:
        path = next(iter(sorted(Path(root).glob(f"*/{session_id}.jsonl"))), None)
        return claude_code.load_session(path) if path else None
    for path in adapter.discover(Path(root)):
        if adapter is not opencode and session_id[:8] not in str(path):
            continue  # paths carry the session id (Codex and Antigravity in full, Gemini its first 8 characters)
        try:
            for session in adapter.load_sessions(path):
                if session.id == session_id:
                    return session
        except OSError:
            continue
    return None


def is_replay(project: str, replay_roots: list[Path] = ()) -> bool:
    if not project:
        return False
    path = Path(project)
    if REPLAY_FOLDER in path.parts:
        return True
    return any(_inside(path, Path(root)) for root in replay_roots)


def _inside(path: Path, root: Path) -> bool:
    for a in {path, path.resolve()}:
        for b in {root, root.resolve()}:
            if a == b or b in a.parents:
                return True
    return False
