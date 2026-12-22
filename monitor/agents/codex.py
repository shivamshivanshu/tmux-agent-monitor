from ..model import Event, Kind, WaitReason
from .base import SKIP

KIND: Kind = Kind.CODEX
ATTENTION_EVENT: Event = Event.REQUEST
NOTIFICATION_TYPES: dict[str, WaitReason] = {}

VALUE_OPTIONS = {"-c", "--config", "-m", "--model", "-C", "--cd", "-a", "--ask-for-approval",
                 "-s", "--sandbox", "-p", "--profile", "--add-dir", "--enable", "--disable",
                 "--local-provider", "--image", "-i", "--remote", "--remote-auth-token-env"}


def is_headless(flags: list[str]) -> bool:
    args = iter(flags)
    for arg in args:
        if arg == "--":
            break
        if arg in VALUE_OPTIONS:
            next(args, None)
        elif not arg.startswith("-"):
            return arg in SKIP
    return False


def resume_command(chat_id: str) -> list[str]:
    return [KIND.value, "resume", chat_id]
