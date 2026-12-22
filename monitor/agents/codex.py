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

COMMANDS = {"exec", "e", "app-server", "mcp-server", "review", "login", "logout", "sandbox",
            "mcp", "completion", "apply", "debug", "features", "plugin", "update", "doctor"}

VALUE_OPTIONS = {"-c", "--config", "-m", "--model", "-C", "--cd", "-a", "--ask-for-approval",
                 "-s", "--sandbox", "-p", "--profile", "--add-dir", "--enable", "--disable",
                 "--local-provider", "--image", "-i", "--remote", "--remote-auth-token-env"}


def wait_reason(payload: dict) -> WaitReason | None:
    return WaitReason.APPROVAL


def is_headless(flags: list[str]) -> bool:
    args = iter(flags)
    for arg in args:
        if arg == "--":
            break
        if arg in VALUE_OPTIONS:
            next(args, None)
        elif not arg.startswith("-"):
            return arg in COMMANDS
    return False


def resume_command(chat_id: str) -> list[str]:
    return [KIND.value, "resume", chat_id]
