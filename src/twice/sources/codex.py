"""Read Codex CLI session logs.

Codex writes one JSONL "rollout" per session under
`~/.codex/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl` (or under `$CODEX_HOME`), and
moves archived ones to `archived_sessions`. Each line is `{"timestamp", "type", "payload"}`.

What becomes an event:
- `event_msg` / `user_message`: what the developer typed -> HUMAN. The `response_item`
  user messages are not used, because they also carry injected context (AGENTS.md,
  environment details).
- `event_msg` / `turn_aborted` -> INTERRUPT
- assistant messages and tool calls (`function_call`, `custom_tool_call`,
  `local_shell_call`) -> ASSISTANT
- tool output -> TOOL_RESULT, or DENIAL when the developer declined the call
- `event_msg` / `token_count`: token usage, added to the latest assistant event

The session id, folder and branch come from `session_meta`, the model from `turn_context`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from twice.model import ASSISTANT, DENIAL, HUMAN, INTERRUPT, TOOL_RESULT, Cost, Event, Session, ToolCall
from twice.sources._common import add_assistant, human_text, short_target

SOURCE = "codex"
LABEL = "Codex"

# Codex answers a declined approval with "exec command rejected by user" or "patch rejected by user".
_DECLINED = re.compile(r"rejected by (?:the )?user", re.IGNORECASE)
_PATCH_FILE = re.compile(r"\*\*\* (?:Add|Update|Delete) File: ([^\n]+)")


def default_root() -> Path:
    home = os.environ.get("CODEX_HOME")
    return Path(home).expanduser() if home else Path.home() / ".codex"


def discover(root: Path | None = None) -> list[Path]:
    root = Path(root) if root else default_root()
    files: list[Path] = []
    for folder in ("sessions", "archived_sessions"):
        if (root / folder).is_dir():
            files += [p for p in (root / folder).rglob("rollout-*.jsonl") if p.is_file()]
    return sorted(files)


def load_sessions(path: Path) -> list[Session]:
    session = load_session(path)
    return [session] if session else []


def load_session(path: Path) -> Session | None:
    events: list[Event] = []
    meta: dict[str, str] = {}
    last_total = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for number, line in enumerate(fh, 1):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict) or not isinstance(rec.get("payload"), dict):
                continue
            rtype, payload, ts = rec.get("type"), rec["payload"], str(rec.get("timestamp") or "")
            uuid = f"L{number}"  # rollouts are append-only, so line numbers are stable ids
            kind = payload.get("type")
            if rtype == "session_meta" and "id" not in meta:
                meta["id"] = str(payload.get("id") or "")
                meta["project"] = str(payload.get("cwd") or "")
                meta["git_branch"] = str((payload.get("git") or {}).get("branch") or "")
            elif rtype == "turn_context" and payload.get("model"):
                meta["model"] = str(payload["model"])
            elif rtype == "event_msg" and kind == "user_message":
                text = human_text(str(payload.get("message") or ""))
                if text:
                    events.append(Event(kind=HUMAN, uuid=uuid, timestamp=ts, text=text))
            elif rtype == "event_msg" and kind == "turn_aborted":
                events.append(Event(kind=INTERRUPT, uuid=uuid, timestamp=ts))
            elif rtype == "event_msg" and kind == "token_count":
                info = payload.get("info")
                if not isinstance(info, dict):
                    continue
                total = info.get("total_token_usage")
                if total == last_total:
                    continue  # the same count, reported again
                last_total = total
                usage = info.get("last_token_usage")
                if isinstance(usage, dict):
                    _charge(events, _usage(usage))
            elif rtype == "response_item":
                _read_item(payload, uuid, ts, events)
    if not events:
        return None
    return Session(
        id=meta.get("id") or Path(path).stem,
        path=str(path),
        source=SOURCE,
        project=meta.get("project", ""),
        git_branch=meta.get("git_branch", ""),
        events=events,
        model=meta.get("model", ""),
    )


def _read_item(item: dict, uuid: str, ts: str, events: list[Event]) -> None:
    kind = item.get("type")
    if kind == "message" and item.get("role") == "assistant":
        parts = [str(c.get("text") or "") for c in item.get("content") or [] if isinstance(c, dict)]
        text = "\n".join(p for p in parts if p).strip()
        if text:
            add_assistant(events, uuid, ts, text=text)
    elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
        name = str(item.get("name") or ("shell" if kind == "local_shell_call" else "tool"))
        add_assistant(events, uuid, ts, calls=[ToolCall(name=name, target=_target(item))])
    elif kind in ("function_call_output", "custom_tool_call_output"):
        output = item.get("output")
        text = output if isinstance(output, str) else json.dumps(output)[:2000] if output is not None else ""
        if _DECLINED.search(text[:500]):
            events.append(Event(kind=DENIAL, uuid=uuid, timestamp=ts))
        else:
            events.append(Event(kind=TOOL_RESULT, uuid=uuid, timestamp=ts, text=text[:300]))


def _target(item: dict) -> str:
    raw = item.get("arguments") if "arguments" in item else item.get("input")
    if isinstance(raw, str):
        match = _PATCH_FILE.search(raw)
        if match:
            return match.group(1).strip()
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return raw.strip().splitlines()[0][:120] if raw.strip() else ""
    if item.get("type") == "local_shell_call":
        raw = (item.get("action") or {})
    if isinstance(raw, dict):
        command = raw.get("cmd", raw.get("command"))
        if isinstance(command, list):
            command = " ".join(str(c) for c in command)
        if isinstance(command, str) and command.strip():
            return command.strip().splitlines()[0][:120]
        return short_target(raw)
    return ""


def _usage(usage: dict) -> Cost:
    def num(key: str) -> int:
        value = usage.get(key)
        return value if isinstance(value, int) and value > 0 else 0

    cached = num("cached_input_tokens")
    # input_tokens includes the cached part; output_tokens includes reasoning.
    return Cost(
        calls=1,
        input_tokens=max(num("input_tokens") - cached, 0) + num("cache_write_input_tokens"),
        cached_tokens=cached,
        output_tokens=num("output_tokens"),
    )


def _charge(events: list[Event], cost: Cost) -> None:
    """Token counts arrive after the call they describe: add them to the latest assistant event."""
    for event in reversed(events):
        if event.kind == HUMAN:
            return
        if event.kind == ASSISTANT:
            event.cost.add(cost)
            return
