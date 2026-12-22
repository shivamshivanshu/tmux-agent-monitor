from typing import Protocol

from ..model import Event, Kind, WaitReason

SKIP = {"exec", "e", "app-server", "mcp-server", "review", "login", "logout", "sandbox",
        "mcp", "completion", "apply", "debug", "features", "plugin", "update", "doctor"}


class Agent(Protocol):
    KIND: Kind
    ATTENTION_EVENT: Event
    NOTIFICATION_TYPES: dict[str, WaitReason]

    def is_headless(self, flags: list[str]) -> bool: ...

    def resume_command(self, chat_id: str) -> list[str]: ...
