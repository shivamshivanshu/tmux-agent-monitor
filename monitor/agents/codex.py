from collections.abc import Iterator
from itertools import pairwise

from ..model import Event, Kind, WaitReason

KIND: Kind = Kind.CODEX
EVENTS: dict[str, Event] = {
    "SessionStart": Event.CAPTURE,
    "UserPromptSubmit": Event.PROMPT,
    "PostToolUse": Event.TOOL,
    "PermissionRequest": Event.REQUEST,
    "Stop": Event.STOP,
    "Interrupt": Event.INTERRUPT,
    "SessionEnd": Event.END,
}
TOAST_EVENT: Event = Event.REQUEST
TURNLESS_STOP = False
VERSIONED_DIR: str | None = None
RESUME = "resume"

COMMANDS = {"exec", "e", "app-server", "mcp-server", "review", "login", "logout", "sandbox",
            "mcp", "completion", "apply", "debug", "features", "plugin", "update", "doctor"}

VALUE_OPTIONS = {"-c", "--config", "-m", "--model", "-C", "--cd", "-a", "--ask-for-approval",
                 "-s", "--sandbox", "-p", "--profile", "--add-dir", "--enable", "--disable",
                 "--local-provider", "--image", "-i", "--remote", "--remote-auth-token-env", "--env"}


def options(flags: list[str]) -> Iterator[tuple[str, str]]:
    args = iter(flags)
    for arg in args:
        if arg == "--":
            break
        key, sep, value = arg.partition("=")
        if key in VALUE_OPTIONS:
            yield key, value if sep else next(args, "")
        elif arg.startswith("-c") and len(arg) > 2:
            yield "-c", arg[2:]
        else:
            yield arg, ""


def automatic_review(flags: list[str]) -> bool:
    automatic = False
    for key, value in options(flags):
        if key == "--approve-for-me":
            automatic = True
        elif key in ("-c", "--config"):
            name, _, reviewer = value.partition("=")
            if name.strip() == "approvals_reviewer":
                mode = reviewer.strip()
                automatic = any(mode in (name, f'"{name}"', f"'{name}'")
                                for name in ("auto_review", "guardian_subagent"))
    return automatic


def wait_reason(payload: dict) -> WaitReason | None:
    from ..process import hook_flags

    return None if automatic_review(hook_flags(KIND)) else WaitReason.APPROVAL


def is_headless(flags: list[str]) -> bool:
    return next((key in COMMANDS for key, _ in options(flags) if not key.startswith("-")), False)


def launched_chat(flags: list[str]) -> str:
    words = [key for key, _ in options(flags)]
    return next((chat for command, chat in pairwise(words) if command == RESUME), "")
