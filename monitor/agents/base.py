from typing import Protocol

from ..model import Event, Evidence, Kind, WaitReason

SKIP = {"exec", "e", "app-server", "mcp-server", "review", "login", "logout", "sandbox",
        "mcp", "completion", "apply", "debug", "features", "plugin", "update", "doctor"}


class Agent(Protocol):
    KIND: Kind
    PROMPT: str
    ATTENTION_EVENT: Event
    NOTIFICATION_TYPES: dict[str, WaitReason]

    def footer(self, lines: list[str]) -> Evidence: ...

    def dialog(self, heading: str, controls: str) -> WaitReason | None: ...

    def composer(self, before: list[str], prompt: list[str]) -> Evidence: ...

    def is_headless(self, flags: list[str]) -> bool: ...

    def resume_command(self, chat_id: str) -> list[str]: ...
