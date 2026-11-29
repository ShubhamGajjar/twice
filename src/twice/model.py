"""Plain data types shared by every part of twice.

A source adapter (Claude Code today, others later) turns a log file into a
`Session`: an ordered list of `Event`s. Mining turns each human message that
follows agent activity into a scored `Turn`. Everything downstream (labeling,
judging, scoring, reports) works on `Turn`s, so adding a new agent only means
writing a new adapter.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

# Event kinds
HUMAN = "human"
ASSISTANT = "assistant"
TOOL_RESULT = "tool_result"
INTERRUPT = "interrupt"  # the developer stopped the agent mid-action
DENIAL = "denial"  # the developer rejected a tool call; text holds any feedback they typed


@dataclass
class ToolCall:
    name: str
    target: str = ""  # file path, command or other short note on what the call touched


@dataclass
class Cost:
    """What the agent spent: API calls, tokens and seconds of work."""

    calls: int = 0
    input_tokens: int = 0  # uncached input plus prompt-cache writes
    cached_tokens: int = 0  # context read back from the prompt cache
    output_tokens: int = 0
    seconds: float = 0.0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.cached_tokens + self.output_tokens

    def add(self, other: Cost) -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.cached_tokens += other.cached_tokens
        self.output_tokens += other.output_tokens
        self.seconds += other.seconds

    def describe(self) -> str:
        """For example "4 min, 3 calls, 1.2M tokens (most of it cached context)"."""
        minutes = self.seconds / 60
        when = f"{minutes:.0f} min" if minutes >= 1 else f"{self.seconds:.0f} s"
        parts = [when, f"{self.calls} call{'s' if self.calls != 1 else ''}", f"{_short(self.tokens)} tokens"]
        text = ", ".join(parts)
        if self.tokens and self.cached_tokens >= self.tokens / 2:
            text += " (most of it cached context)"
        return text

    def to_dict(self) -> dict:
        return {**asdict(self), "tokens": self.tokens}

    @classmethod
    def from_dict(cls, data: dict | None) -> Cost:
        data = data or {}
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


def _short(n: int) -> str:
    for size, suffix in ((1_000_000, "M"), (1_000, "k")):
        if n >= size:
            value = n / size
            return (f"{value:.0f}" if value >= 100 else f"{value:.1f}".rstrip("0").rstrip(".")) + suffix
    return str(n)


@dataclass
class Event:
    kind: str
    uuid: str
    timestamp: str
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_name: str = ""
    is_error: bool = False
    cost: Cost = field(default_factory=Cost)  # assistant events: the API calls behind them


@dataclass
class Session:
    id: str
    path: str
    source: str
    project: str
    git_branch: str
    events: list[Event]
    model: str = ""  # the last model used in the session

    @property
    def started(self) -> str:
        return next((e.timestamp for e in self.events if e.timestamp), "")

    @property
    def ended(self) -> str:
        return next((e.timestamp for e in reversed(self.events) if e.timestamp), "")


@dataclass
class Turn:
    """One human message that followed agent activity, scored as a possible correction."""

    id: str  # "<session id>:<event uuid>", stable across runs
    session_id: str
    source: str
    project: str
    git_branch: str
    timestamp: str
    text: str  # redacted
    context: str  # what the agent did just before, redacted
    signals: list[str]
    score: float
    is_candidate: bool
    cost: Cost = field(default_factory=Cost)  # what the agent spent answering this message

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Turn:
        fields = {k: data[k] for k in cls.__dataclass_fields__ if k in data and k != "cost"}
        return cls(**fields, cost=Cost.from_dict(data.get("cost")))
