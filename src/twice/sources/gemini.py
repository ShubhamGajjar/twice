"""Read Gemini CLI session logs.

Gemini CLI saves each session as one JSON file under
`~/.gemini/tmp/<project>/chats/session-<time>-<id>.json` (or under `$GEMINI_CLI_HOME`), with
the project's folder recorded in `~/.gemini/tmp/<project>/.project_root`. Each file holds
`{"sessionId", "startTime", "messages": [...]}`.

What becomes an event:
- `user` messages -> HUMAN (slash commands are skipped)
- `gemini` messages: text and `toolCalls` -> ASSISTANT, with the message's `tokens`
- a tool call with status `cancelled` (the developer declined it) -> DENIAL; others -> TOOL_RESULT
- the `info` message "Request cancelled." -> INTERRUPT
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from twice.model import DENIAL, HUMAN, INTERRUPT, TOOL_RESULT, Cost, Event, Session, ToolCall
from twice.sources._common import add_assistant, human_text, short_target

SOURCE = "gemini"
LABEL = "Gemini CLI"
_CANCELLED = "Request cancelled."


def default_root() -> Path:
    home = os.environ.get("GEMINI_CLI_HOME")
    if home:
        base = Path(home).expanduser()
        return base / ".gemini" if (base / ".gemini").is_dir() else base
    return Path.home() / ".gemini"


def discover(root: Path | None = None) -> list[Path]:
    root = Path(root) if root else default_root()
    tmp = root / "tmp"
    if not tmp.is_dir():
        return []
    return sorted(p for p in tmp.glob("*/chats/session-*.json") if p.is_file())


def load_sessions(path: Path) -> list[Session]:
    session = load_session(path)
    return [session] if session else []


def load_session(path: Path) -> Session | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        return None
    events: list[Event] = []
    model = ""
    for message in data["messages"]:
        if not isinstance(message, dict):
            continue
        kind, uuid, ts = message.get("type"), str(message.get("id") or ""), str(message.get("timestamp") or "")
        if kind == "user":
            text = human_text(_text(message.get("content")))
            if text:
                events.append(Event(kind=HUMAN, uuid=uuid, timestamp=ts, text=text))
        elif kind == "info" and _text(message.get("content")).strip() == _CANCELLED:
            events.append(Event(kind=INTERRUPT, uuid=uuid, timestamp=ts))
        elif kind == "gemini":
            model = str(message.get("model") or model)
            calls = message.get("toolCalls") if isinstance(message.get("toolCalls"), list) else []
            add_assistant(
                events, uuid, ts,
                text=_text(message.get("content")).strip(),
                calls=[ToolCall(name=str(c.get("name") or "tool"), target=short_target(c.get("args"))) for c in calls if isinstance(c, dict)],
                cost=_usage(message.get("tokens")),
            )
            for i, call in enumerate(c for c in calls if isinstance(c, dict)):
                status = str(call.get("status") or "")
                name = str(call.get("name") or "")
                if status == "cancelled":
                    events.append(Event(kind=DENIAL, uuid=f"{uuid}:{i}", timestamp=str(call.get("timestamp") or ts), tool_name=name))
                else:
                    events.append(Event(kind=TOOL_RESULT, uuid=f"{uuid}:{i}", timestamp=str(call.get("timestamp") or ts),
                                        tool_name=name, is_error=status == "error"))
    if not events:
        return None
    return Session(
        id=str(data.get("sessionId") or Path(path).stem),
        path=str(path),
        source=SOURCE,
        project=_project(Path(path)),
        git_branch="",
        events=events,
        model=model,
    )


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("text"))
    return ""


def _usage(tokens) -> Cost:
    if not isinstance(tokens, dict):
        return Cost()

    def num(key: str) -> int:
        value = tokens.get(key)
        return value if isinstance(value, int) and value > 0 else 0

    cached = num("cached")
    # "input" includes the cached part; "thoughts" are billed as output.
    return Cost(
        calls=1,
        input_tokens=max(num("input") - cached, 0) + num("tool"),
        cached_tokens=cached,
        output_tokens=num("output") + num("thoughts"),
    )


def _project(path: Path) -> str:
    marker = path.parent.parent / ".project_root"
    try:
        return marker.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
