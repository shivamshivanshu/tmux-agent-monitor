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
class Evidence:
    phase: Phase
    rule: str
    source: str


@dataclass(frozen=True)
class PaneState:
    fingerprint: str
    kind: Kind
    phase: Phase
    unread: bool
    since: float
    source: str
    rule: str
    session: str = ""
    turn: str = ""
    revision: int = 0
    closed: bool = False
    held: Phase | None = None
    held_rule: str = ""
    previous_turn: str = ""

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
    INTERRUPT = "Interrupt"

    @property
    def requests_attention(self) -> bool:
        return self in (Event.NOTIFY, Event.REQUEST)

    @property
    def closes_turn(self) -> bool:
        return self in (Event.STOP, Event.INTERRUPT, Event.END)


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
    previous_turn: str = ""
    acknowledged: bool = False

    @property
    def rule(self) -> str:
        if self.event == Event.REQUEST:
            return WaitReason.APPROVAL.value
        return self.reason.value if self.reason else self.event.value.lower()
