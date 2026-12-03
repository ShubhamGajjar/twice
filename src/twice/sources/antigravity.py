"""Read Antigravity CLI (`agy`) conversations.

agy replaced Gemini CLI for individual Google accounts in 2026. It keeps each conversation's
transcript as JSON lines in
`~/.gemini/antigravity-cli/brain/<conversation id>/.system_generated/logs/transcript_full.jsonl`
(the Antigravity app and IDE use `antigravity/` and `antigravity-ide/` in place of
`antigravity-cli/`). The project folder is not in the transcript: it comes from
`conversation_summaries.db` next to `brain/`, which also marks subagent conversations.
Conversations deleted in agy are skipped, though their transcripts stay on disk.

Each line is one step: `{"step_index", "source", "type", "status", "created_at", ...}`.

What becomes an event:
- `USER_INPUT` steps typed by the developer (`USER_EXPLICIT`) -> HUMAN, the text inside
  `<USER_REQUEST>` (slash commands are skipped)
- `PLANNER_RESPONSE` steps: `content` and `tool_calls` -> ASSISTANT, with the step's tokens
- the tool's result step: "user denied permission" -> DENIAL; otherwise TOOL_RESULT
- a step left `CANCELED`, `INTERRUPTED` or `HALTED` -> INTERRUPT (these statuses are agy's own;
  an interrupted step hasn't been seen in a real transcript yet)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlparse

from twice.model import DENIAL, HUMAN, INTERRUPT, TOOL_RESULT, Cost, Event, Session, ToolCall
from twice.sources._common import add_assistant, human_text, short_target

SOURCE = "antigravity"
LABEL = "Antigravity CLI"
PRODUCTS = ("antigravity-cli", "antigravity", "antigravity-ide")
_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_WRAPPER = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</\1>", re.DOTALL)
_DENIED = re.compile(r"user denied permission|denied by (the )?user", re.IGNORECASE)
_STOPPED = {"CANCELED", "INTERRUPTED", "HALTED"}


def default_root() -> Path:
    home = os.environ.get("GEMINI_CLI_HOME")
    if home:
        base = Path(home).expanduser()
        return base / ".gemini" if (base / ".gemini").is_dir() else base
    return Path.home() / ".gemini"


def _product_dirs(root: Path) -> list[Path]:
    if (root / "brain").is_dir():
        return [root]  # pointed straight at antigravity-cli/
    return [root / name for name in PRODUCTS if (root / name / "brain").is_dir()]


def discover(root: Path | None = None) -> list[Path]:
    root = Path(root) if root else default_root()
    out = []
    for product in _product_dirs(root):
        for logs in sorted(product.glob("brain/*/.system_generated/logs")):
            full, short = logs / "transcript_full.jsonl", logs / "transcript.jsonl"
            if full.is_file():
                out.append(full)
            elif short.is_file():
                out.append(short)
    return out


def load_sessions(path: Path) -> list[Session]:
    session = load_session(path)
    return [session] if session else []


def load_session(path: Path) -> Session | None:
    path = Path(path)
    conversation = path.parents[2].name
    product = path.parents[4]
    info = _summaries(product / "conversation_summaries.db").get(conversation, {})
    if info.get("parent"):
        return None  # a subagent's conversation, not the developer's
    if _deleted(product, conversation):
        return None
    events: list[Event] = []
    model = ""
    pending: list[str] = []  # tool names waiting for their result step
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            step = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(step, dict):
            continue
        kind, status = str(step.get("type") or ""), str(step.get("status") or "")
        uuid, ts = f"S{step.get('step_index', len(events))}", str(step.get("created_at") or "")
        if status in _STOPPED:
            if not events or events[-1].kind != INTERRUPT:
                events.append(Event(kind=INTERRUPT, uuid=uuid, timestamp=ts))
            pending.clear()
            continue
        if kind == "USER_INPUT":
            pending.clear()
            if step.get("source") != "USER_EXPLICIT":
                continue
            text = human_text(_request(str(step.get("content") or "")))
            if text:
                events.append(Event(kind=HUMAN, uuid=uuid, timestamp=ts, text=text))
        elif kind == "PLANNER_RESPONSE":
            model = str(step.get("model") or model)
            calls = [c for c in step.get("tool_calls") or [] if isinstance(c, dict)]
            add_assistant(
                events, uuid, ts,
                text=str(step.get("content") or "").strip(),
                calls=[ToolCall(name=str(c.get("name") or "tool"), target=short_target(_args(c.get("args")))) for c in calls],
                cost=_usage(step),
            )
            pending = [str(c.get("name") or "tool") for c in calls]
        elif pending and step.get("source") == "MODEL":
            name = pending.pop(0)
            error = str(step.get("error") or "")
            if status == "ERROR" and _DENIED.search(error):
                events.append(Event(kind=DENIAL, uuid=uuid, timestamp=ts, tool_name=name))
            else:
                events.append(Event(kind=TOOL_RESULT, uuid=uuid, timestamp=ts, tool_name=name, is_error=status == "ERROR"))
    if not events:
        return None
    return Session(
        id=conversation,
        path=str(path),
        source=SOURCE,
        project=info.get("project") or _last_workspace(product, conversation),
        git_branch="",
        events=events,
        model=model,
    )


def _deleted(product: Path, conversation: str) -> bool:
    """`agy conversations clean` removes a conversation from agy but leaves its transcript behind."""
    saved = product / "conversations"
    return saved.is_dir() and not any(saved.glob(f"{conversation}.*"))


def _request(content: str) -> str:
    """The developer's text, without the metadata agy wraps around it."""
    found = _REQUEST.search(content)
    return found.group(1) if found else _WRAPPER.sub("", content).strip()


def _args(args) -> dict:
    """Tool arguments; `transcript.jsonl` stores each value as a JSON string."""
    if not isinstance(args, dict):
        return {}
    out = {}
    for key, value in args.items():
        if isinstance(value, str) and value.startswith('"'):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        out[key] = value
    # agy's argument names, mapped to the ones short_target knows
    for theirs, ours in (("Path", "path"), ("AbsolutePath", "path"), ("TargetFile", "path"), ("CommandLine", "command"),
                         ("Url", "url"), ("Query", "pattern"), ("Pattern", "pattern")):
        if theirs in out and ours not in out:
            out[ours] = out[theirs]
    return out


def _usage(step: dict) -> Cost:
    def num(key: str) -> int:
        value = step.get(key)
        return value if isinstance(value, int) and value > 0 else 0

    if not any(num(k) for k in ("input_tokens", "output_tokens", "cache_read_tokens")):
        return Cost()
    # input_tokens leaves out cache reads (total_tokens = input + output in agy's own usage).
    return Cost(calls=1, input_tokens=num("input_tokens"), cached_tokens=num("cache_read_tokens"),
                output_tokens=num("output_tokens") + num("thinking_tokens"))


def _summaries(db: Path) -> dict[str, dict]:
    """conversation id -> {"project", "parent"} from agy's summary database."""
    try:
        stamp = db.stat().st_mtime_ns
    except OSError:
        return {}
    return _read_summaries(str(db), stamp)


@lru_cache(maxsize=8)
def _read_summaries(db: str, stamp: int) -> dict[str, dict]:
    rows = []
    for query in ("mode=ro", "mode=ro&immutable=1"):  # agy keeps the database locked while it runs
        try:
            con = sqlite3.connect(f"file:{db}?{query}", uri=True)
            try:
                cols = {r[1] for r in con.execute("PRAGMA table_info(conversation_summaries)")}
                parent = "parent_conversation_id" if "parent_conversation_id" in cols else "''"
                rows = con.execute(f"SELECT conversation_id, workspace_uris, {parent} FROM conversation_summaries").fetchall()
            finally:
                con.close()
            break
        except sqlite3.Error:
            continue
    out = {}
    for conversation, uris, parent in rows:
        out[str(conversation)] = {"project": _first_path(uris), "parent": str(parent or "")}
    return out


def _first_path(uris) -> str:
    try:
        values = json.loads(uris) if isinstance(uris, str) else []
    except json.JSONDecodeError:
        values = [uris]
    for uri in values if isinstance(values, list) else []:
        if isinstance(uri, str) and uri.startswith("file://"):
            return unquote(urlparse(uri).path)
    return ""


def _last_workspace(product: Path, conversation: str) -> str:
    """Fallback: agy's cache of the latest conversation per folder."""
    try:
        latest = json.loads((product / "cache" / "last_conversations.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if isinstance(latest, dict):
        for folder, conv in latest.items():
            if conv == conversation:
                return str(folder)
    return ""
