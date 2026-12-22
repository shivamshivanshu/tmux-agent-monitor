from typing import Protocol

from ..model import Event, Kind, WaitReason

COMMON_EVENTS = {event.value: event for event in (
    Event.CAPTURE, Event.PROMPT, Event.TOOL, Event.REQUEST, Event.STOP, Event.INTERRUPT, Event.END,
)}


class Agent(Protocol):
    KIND: Kind
    EVENTS: dict[str, Event]
    TOAST_EVENT: Event
    TURNLESS_STOP: bool
    VERSIONED_DIR: str | None
    RESUME: str

    def wait_reason(self, payload: dict) -> WaitReason | None: ...

    def is_headless(self, flags: list[str]) -> bool: ...

    def launched_chat(self, flags: list[str]) -> str: ...
