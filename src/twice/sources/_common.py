"""Small helpers shared by the source adapters."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from twice.model import ASSISTANT, Cost, Event, ToolCall

# Text agents inject into the conversation on the developer's behalf.
HARNESS_PREFIXES = (
    "<environment_context>",
    "<user_instructions>",
    "<system-reminder>",
    "<task-notification>",
    "<command-",
    "<local-command-",
    "# AGENTS.md instructions",
)
_IMAGE_MARKER = re.compile(r"\[Image(?: #\d+)?[^\]]*\]")
_SLASH_COMMAND = re.compile(r"^/[a-z][\w:-]*(\s|$)")


def human_text(text: str) -> str:
    """What the developer typed, or "" for injected text and slash commands."""
    stripped = (text or "").strip()
    if not stripped or stripped.startswith(HARNESS_PREFIXES) or _SLASH_COMMAND.match(stripped):
        return ""
    return _IMAGE_MARKER.sub("", stripped).strip()


def add_assistant(
    events: list[Event], uuid: str, ts: str, text: str = "", calls: list[ToolCall] | None = None, cost: Cost | None = None
) -> Event:
    """Add assistant output, merged into the previous event when the agent is still going."""
    calls = calls or []
    if events and events[-1].kind == ASSISTANT:
        prev = events[-1]
        prev.text = f"{prev.text}\n{text}".strip() if text else prev.text
        prev.tool_calls.extend(calls)
        prev.timestamp = ts or prev.timestamp
        if cost:
            prev.cost.add(cost)
        return prev
    event = Event(kind=ASSISTANT, uuid=uuid, timestamp=ts, text=text, tool_calls=calls, cost=cost or Cost())
    events.append(event)
    return event


def short_target(tool_input) -> str:
    """A short note on what a tool call touched: a path, a command or a pattern."""
    if not isinstance(tool_input, dict):
        return ""
    for key in ("file_path", "filePath", "absolute_path", "notebook_path", "path", "dir_path", "url", "pattern"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value[:200]
    for key in ("command", "cmd"):
        value = tool_input.get(key)
        if isinstance(value, list):
            value = " ".join(str(v) for v in value)
        if isinstance(value, str) and value.strip():
            return value.strip().splitlines()[0][:120]
    description = tool_input.get("description")
    return description[:120] if isinstance(description, str) else ""


def iso_from_ms(value) -> str:
    if not isinstance(value, (int, float)) or value <= 0:
        return ""
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
