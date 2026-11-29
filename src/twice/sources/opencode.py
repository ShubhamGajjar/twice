"""Read OpenCode session logs.

OpenCode keeps every session in one SQLite database, `~/.local/share/opencode/opencode.db`
(or under `$XDG_DATA_HOME/opencode`). It is opened read-only. Two layouts exist:

- **2.3 and later:** `session_v2` rows, with `session_message` rows of type `user`,
  `assistant` (one per model call: `content` blocks, `tokens`, `model`) and `idle`.
- **earlier:** `session`, `message` and `part` rows (`text`, `tool`, `step-finish` parts).

Sessions in the newer layout win when both hold the same id. Subagent sessions (with a
parent) are skipped.

What becomes an event:
- user text -> HUMAN
- assistant text and tool calls -> ASSISTANT, with token usage
- a tool call the developer rejected -> DENIAL (with any feedback); a call refused by a
  permission rule is an ordinary failed TOOL_RESULT, since it isn't the developer's judgment
- an aborted reply -> INTERRUPT
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from twice.model import DENIAL, HUMAN, INTERRUPT, TOOL_RESULT, Cost, Event, Session, ToolCall
from twice.sources._common import add_assistant, human_text, iso_from_ms, short_target

SOURCE = "opencode"
LABEL = "OpenCode"
_FEEDBACK = re.compile(r"(?:feedback:|The user rejected [^:\n]*:)\s*(.+)$", re.DOTALL | re.IGNORECASE)


def default_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".local" / "share") / "opencode"


def discover(root: Path | None = None) -> list[Path]:
    root = Path(root) if root else default_root()
    if not root.is_dir():
        return []
    return sorted(p for p in root.glob("opencode*.db") if p.is_file())


def load_sessions(path: Path) -> list[Session]:
    try:
        with closing(sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True, timeout=5)) as db:
            tables = {row[0] for row in db.execute("select name from sqlite_master where type = 'table'")}
            sessions: dict[str, Session] = {}
            if {"session", "message", "part"} <= tables:
                for session in _legacy(db, path):
                    sessions[session.id] = session
            if {"session_v2", "session_message"} <= tables:
                for session in _current(db, path):
                    sessions[session.id] = session
            return list(sessions.values())
    except sqlite3.Error as exc:
        raise OSError(f"cannot read {path}: {exc}") from exc


def _current(db: sqlite3.Connection, path: Path) -> list[Session]:
    out = []
    rows = db.execute("select id, directory from session_v2 where parent_id is null order by time_created").fetchall()
    for session_id, directory in rows:
        events: list[Event] = []
        model = ""
        query = "select id, type, time_created, data from session_message where session_id = ? order by seq"
        for msg_id, kind, created, raw in db.execute(query, (session_id,)):
            data = _json(raw)
            ts = iso_from_ms(((data.get("time") or {}).get("created")) or created)
            if kind == "user":
                text = human_text(str(data.get("text") or ""))
                if text:
                    events.append(Event(kind=HUMAN, uuid=msg_id, timestamp=ts, text=text))
            elif kind == "assistant":
                model = str((data.get("model") or {}).get("id") or model) if isinstance(data.get("model"), dict) else model
                blocks = [b for b in data.get("content") or [] if isinstance(b, dict)]
                text = "\n".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text").strip()
                tools = [b for b in blocks if b.get("type") == "tool"]
                done = iso_from_ms((data.get("time") or {}).get("completed")) or ts
                add_assistant(
                    events, msg_id, done, text=text,
                    calls=[ToolCall(name=str(b.get("name") or "tool"), target=_target((b.get("state") or {}).get("input"))) for b in tools],
                    cost=_usage(data.get("tokens")),
                )
                for block in tools:
                    events.append(_tool_result(block.get("state") or {}, f"{msg_id}:{block.get('id')}", done, str(block.get("name") or "")))
                if _aborted(data.get("error")):
                    events.append(Event(kind=INTERRUPT, uuid=f"{msg_id}:abort", timestamp=done))
            elif kind == "idle" and str(data.get("outcome") or "") in ("aborted", "cancelled", "interrupted"):
                events.append(Event(kind=INTERRUPT, uuid=msg_id, timestamp=ts))
        if events:
            out.append(Session(id=session_id, path=str(path), source=SOURCE, project=directory or "",
                               git_branch="", events=events, model=model))
    return out


def _legacy(db: sqlite3.Connection, path: Path) -> list[Session]:
    out = []
    rows = db.execute("select id, directory from session where parent_id is null order by time_created").fetchall()
    for session_id, directory in rows:
        parts: dict[str, list[tuple[str, dict]]] = {}
        for msg_id, part_id, raw in db.execute(
            "select message_id, id, data from part where session_id = ? order by message_id, id", (session_id,)
        ):
            parts.setdefault(msg_id, []).append((part_id, _json(raw)))
        events: list[Event] = []
        model = ""
        query = "select id, time_created, data from message where session_id = ? order by time_created, id"
        for msg_id, created, raw in db.execute(query, (session_id,)):
            data = _json(raw)
            times = data.get("time") or {}
            ts = iso_from_ms(times.get("created") or created)
            mine = [p for _, p in parts.get(msg_id, [])]
            if data.get("role") == "user":
                typed = [str(p.get("text") or "") for p in mine if p.get("type") == "text" and not p.get("synthetic")]
                text = human_text("\n".join(typed))
                if text:
                    events.append(Event(kind=HUMAN, uuid=msg_id, timestamp=ts, text=text))
            elif data.get("role") == "assistant":
                model = str(data.get("modelID") or model)
                done = iso_from_ms(times.get("completed")) or ts
                text = "\n".join(str(p.get("text") or "") for p in mine if p.get("type") == "text").strip()
                tools = [p for p in mine if p.get("type") == "tool"]
                steps = [p for p in mine if p.get("type") == "step-finish"]
                cost = Cost()
                for step in steps or [data]:
                    cost.add(_usage(step.get("tokens")))
                add_assistant(
                    events, msg_id, done, text=text,
                    calls=[ToolCall(name=str(p.get("tool") or "tool"), target=_target((p.get("state") or {}).get("input"))) for p in tools],
                    cost=cost,
                )
                for part in tools:
                    events.append(_tool_result(part.get("state") or {}, f"{msg_id}:{part.get('callID')}", done, str(part.get("tool") or "")))
                if _aborted(data.get("error")):
                    events.append(Event(kind=INTERRUPT, uuid=f"{msg_id}:abort", timestamp=done))
        if events:
            out.append(Session(id=session_id, path=str(path), source=SOURCE, project=directory or "",
                               git_branch="", events=events, model=model))
    return out


def _tool_result(state: dict, uuid: str, ts: str, tool: str) -> Event:
    error = state.get("error")
    if state.get("status") == "error" and _rejected(error):
        message = error.get("message") if isinstance(error, dict) else str(error)
        match = _FEEDBACK.search(str(message or ""))
        return Event(kind=DENIAL, uuid=uuid, timestamp=ts, text=match.group(1).strip() if match else "", tool_name=tool)
    return Event(kind=TOOL_RESULT, uuid=uuid, timestamp=ts, tool_name=tool, is_error=state.get("status") == "error",
                 text=str(error.get("message") if isinstance(error, dict) else error or "")[:300])


def _rejected(error) -> bool:
    """The developer said no (not a permission rule, which says 'specified a rule')."""
    if isinstance(error, dict):
        if str(error.get("type") or "") in ("permission.rejected", "permission.corrected"):
            return True
        error = error.get("message")
    text = str(error or "")
    return ("rejected permission" in text or "The user rejected" in text or "CorrectedError" in text) and "specified a rule" not in text


def _aborted(error) -> bool:
    if not error:
        return False
    if isinstance(error, dict):
        return "abort" in f"{error.get('name', '')} {error.get('type', '')}".lower()
    return "abort" in str(error).lower()


def _usage(tokens) -> Cost:
    if not isinstance(tokens, dict):
        return Cost()
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}

    def num(source: dict, key: str) -> int:
        value = source.get(key)
        return int(value) if isinstance(value, (int, float)) and value > 0 else 0

    # "input" excludes cache reads and writes; reasoning is billed as output.
    return Cost(
        calls=1,
        input_tokens=num(tokens, "input") + num(cache, "write"),
        cached_tokens=num(cache, "read"),
        output_tokens=num(tokens, "output") + num(tokens, "reasoning"),
    )


def _target(tool_input) -> str:
    return short_target(tool_input) if isinstance(tool_input, dict) else ""


def _json(raw) -> dict:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}
