from typing import Protocol

from ..model import Event, Kind, WaitReason

SKIP = {"exec", "e", "app-server", "mcp-server", "review", "login", "logout", "sandbox",
        "mcp", "completion", "apply", "debug", "features", "plugin", "update", "doctor"}


class Agent(Protocol):
    KIND: Kind
    EVENTS: dict[str, Event]
    TOAST_EVENT: Event
    TURNLESS_STOP: bool

    def wait_reason(self, payload: dict) -> WaitReason | None: ...

    def is_headless(self, flags: list[str]) -> bool: ...

    def resume_command(self, chat_id: str) -> list[str]: ...
