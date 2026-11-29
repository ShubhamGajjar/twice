"""Turn sessions into scored turns.

A turn is a human message that follows agent activity: the agent said or did
something, and then the developer spoke. The first message of a session, and
messages typed before the agent has acted, are never corrections and are left
out, so every statistic downstream is over the same population.

A rejected tool call where the developer typed feedback is also a turn: the
feedback is the correction.

Each turn also records what the agent spent answering it (API calls, tokens,
seconds), up to the developer's next message. For a correction, that is the
cost of the redo: what a rule that prevents the mistake would save.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from twice.model import ASSISTANT, DENIAL, HUMAN, INTERRUPT, Cost, Event, Session, Turn
from twice.redact import redact
from twice.signals import DEFAULT_THRESHOLD, score_text

_HOME = str(Path.home())
_PASTED_BLOCK = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>", re.DOTALL)
_PASTED_OPEN = re.compile(r"<pasted_content\b[^>]*>.*\Z", re.DOTALL)
_PASTED_MARKER = re.compile(r"\[Pasted text #\d+[^\]]*\]")


def turns_from_session(session: Session, threshold: float = DEFAULT_THRESHOLD) -> list[Turn]:
    turns: list[Turn] = []
    window: list[Event] = []  # events since the developer last spoke
    events = session.events
    for index, event in enumerate(events):
        if _developer_spoke(event):
            if event.kind == DENIAL:
                turn = _turn(session, event, event.text, window + [event], {DENIAL}, threshold)
            elif any(e.kind == ASSISTANT for e in window):
                kinds = {e.kind for e in window} & {INTERRUPT, DENIAL}
                turn = _turn(session, event, event.text, window, kinds, threshold)
            else:
                turn = None
            if turn:
                turn.cost = response_cost(event, events[index + 1:])
                turns.append(turn)
            window = []
        else:
            window.append(event)
    return turns


def response_cost(message: Event, following: list[Event]) -> Cost:
    """What the agent spent after `message`, up to the developer's next message."""
    cost = Cost()
    last = ""
    for event in following:
        if _developer_spoke(event):
            break
        cost.add(event.cost)
        if event.kind != INTERRUPT:
            last = event.timestamp or last
    start, end = _when(message.timestamp), _when(last)
    if start and end and end > start:
        cost.seconds = round((end - start).total_seconds(), 1)
    return cost


def mine(sessions: Iterable[Session], threshold: float = DEFAULT_THRESHOLD) -> list[Turn]:
    turns: list[Turn] = []
    for session in sessions:
        turns.extend(turns_from_session(session, threshold))
    return turns


def describe_activity(events: list[Event], max_calls: int = 5) -> str:
    """A short, redacted note on what the agent did right before the developer spoke."""
    lines: list[str] = []
    calls = [call for e in events if e.kind == ASSISTANT for call in e.tool_calls]
    if calls:
        shown = calls[-max_calls:]
        more = len(calls) - len(shown)
        parts = [f"{c.name} {_shorten_path(c.target)}".strip() for c in shown]
        prefix = f"(+{more} earlier) " if more else ""
        lines.append("Tool calls: " + prefix + "; ".join(parts))
    said = next((e.text for e in reversed(events) if e.kind == ASSISTANT and e.text), "")
    if said:
        lines.append("Agent said: " + _clip(said, 400, keep_end=True))
    for e in events:
        if e.kind == INTERRUPT:
            lines.append("The developer interrupted the agent.")
        elif e.kind == DENIAL:
            lines.append(f"The developer rejected a {e.tool_name or 'tool'} call.")
    return redact("\n".join(lines))


def own_words(text: str) -> str:
    """The developer's own words: pasted material (transcripts, logs, documents) replaced by a marker.

    Pasted text is full of "don't", "no" and "again" that the developer didn't say to the agent,
    so it must not count toward a correction.
    """
    text = _PASTED_BLOCK.sub(" [pasted text] ", text)
    text = _PASTED_OPEN.sub(" [pasted text] ", text)  # a block cut off before its closing tag
    text = _PASTED_MARKER.sub(" [pasted text] ", text)
    return " ".join(text.split()) if "[pasted text]" in text else text.strip()


def _turn(session: Session, event: Event, text: str, window: list[Event], kinds: set[str], threshold: float) -> Turn:
    text = own_words(text)
    score, signals = score_text(text.replace("[pasted text]", " "), kinds)
    return Turn(
        id=f"{session.id}:{event.uuid}",
        session_id=session.id,
        source=session.source,
        project=session.project,
        git_branch=session.git_branch,
        timestamp=event.timestamp,
        text=redact(text),
        context=describe_activity(window),
        signals=signals,
        score=score,
        is_candidate=score >= threshold,
    )


def _developer_spoke(event: Event) -> bool:
    return event.kind == HUMAN or (event.kind == DENIAL and bool(event.text))


def _when(timestamp: str) -> datetime | None:
    try:
        return datetime.fromisoformat(timestamp.replace("Z", "+00:00")) if timestamp else None
    except ValueError:
        return None


def _shorten_path(value: str) -> str:
    return value.replace(_HOME, "~", 1) if value else value


def _clip(text: str, limit: int, keep_end: bool = False) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return "..." + text[-limit:] if keep_end else text[:limit] + "..."
