from dataclasses import dataclass
from enum import StrEnum

MAX_FRAME = 64 * 1024


class Kind(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"


class Phase(StrEnum):
    UNKNOWN = "unknown"
    IDLE = "idle"
    WORKING = "working"
    WAITING = "waiting"
    SUSPENDED = "suspended"


class FeedMode(StrEnum):
    SUMMARY = "summary"
    DETAIL = "detail"


class AlertAction(StrEnum):
    ON = "on"
    OFF = "off"
    RESTORE_HOOKS = "restore-hooks"


class WaitReason(StrEnum):
    APPROVAL = "approval"
    PERMISSION = "permission"
    QUESTION = "question"
    GENERIC = "generic"


@dataclass(frozen=True, slots=True)
class Alias:
    session: str
    window: str
    index: int

    def target(self, pane: str) -> str:
        return f"{self.session}:{self.window}.{pane}"


@dataclass(frozen=True, slots=True)
class PaneRef:
    pane: str
    aliases: tuple[Alias, ...]
    index: int
    tty: str
    root: int
    width: int
    height: int
    dead: bool
    generation: int | None
    record: str = ""
    mark: str = ""
    label: str = ""
    mode: bool = False
    ignored: bool = False
    inbox: str = ""


@dataclass(frozen=True)
class Identity:
    kind: Kind
    fingerprint: str
    pid: int
    group: int
    provenance: str
    stopped: bool = False


@dataclass(frozen=True)
class Unknown:
    reason: str


@dataclass(frozen=True)
class Absent:
    reason: str


@dataclass(frozen=True)
class Screen:
    text: str


@dataclass(frozen=True)
class Evidence:
    phase: Phase
    rule: str
    source: str = "screen"


@dataclass(frozen=True)
class PaneState:
    fingerprint: str
    kind: Kind
    phase: Phase
    unread: bool
    since: float
    source: str
    rule: str
    generation: int | None = None
    width: int = 0
    height: int = 0
    ready: float | None = None
    seen: bool = False
    uncertain: float | None = None
    session: str = ""
    turn: str = ""
    revision: int = 0
    closed: bool = False
    redraw: float | None = None

    @property
    def armed(self) -> bool:
        return self.phase in (Phase.WORKING, Phase.WAITING) and self.uncertain is None

    @property
    def needs_followup(self) -> bool:
        return self.ready is not None or self.uncertain is not None or self.redraw is not None

    @property
    def needs_attention(self) -> bool:
        return self.mark in ("W", "D")

    @property
    def label_prefix(self) -> str:
        return self.fingerprint + "_"

    @property
    def mark(self) -> str:
        if self.phase == Phase.IDLE and self.unread:
            return "D"
        if self.phase == Phase.WAITING:
            return "W"
        return "R" if self.phase == Phase.WORKING else ""


@dataclass(frozen=True, slots=True)
class Row:
    ref: PaneRef
    state: PaneState

    @property
    def key(self) -> tuple[str, str]:
        return self.ref.pane, self.state.fingerprint


class Event(StrEnum):
    PROMPT = "UserPromptSubmit"
    TOOL = "PostToolUse"
    REQUEST = "PermissionRequest"
    NOTIFY = "Notification"
    STOP = "Stop"
    END = "SessionEnd"
    SAMPLE = "sample"


@dataclass(frozen=True)
class Hint:
    epoch: str
    fingerprint: str
    kind: Kind
    revision: int
    event: Event
    session: str = ""
    turn: str = ""
    opened: bool = False
    reason: WaitReason | None = None

    @property
    def rule(self) -> str:
        return self.reason.value if self.reason else self.event.value.lower()

    @property
    def received(self) -> float:
        return self.revision / 1_000_000_000
