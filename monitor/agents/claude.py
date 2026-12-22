from ..model import Event, Kind, WaitReason

KIND: Kind = Kind.CLAUDE
EVENTS: dict[str, Event] = {
    "UserPromptSubmit": Event.PROMPT,
    "PostToolUse": Event.TOOL,
    "PostToolUseFailure": Event.TOOL,
    "PermissionRequest": Event.REQUEST,
    "Notification": Event.NOTIFY,
    "Stop": Event.STOP,
    "Interrupt": Event.INTERRUPT,
    "SessionEnd": Event.END,
}
TOAST_EVENT: Event = Event.NOTIFY
TURNLESS_STOP = True
NOTIFICATION_REASONS = {
    "permission_prompt": WaitReason.PERMISSION,
    "elicitation_dialog": WaitReason.QUESTION,
}


def wait_reason(payload: dict) -> WaitReason | None:
    if payload["hook_event_name"] == "Notification":
        subtype = payload.get("notification_type")
        return NOTIFICATION_REASONS.get(subtype) if isinstance(subtype, str) else None
    # Claude reports no event when a tool is approved, so a wait on any other tool would outlast the prompt.
    return WaitReason.QUESTION if payload.get("tool_name") == "AskUserQuestion" else None


def is_headless(flags: list[str]) -> bool:
    return any(arg in ("-p", "--print") or arg.startswith("--print=") for arg in flags)


def resume_command(chat_id: str) -> list[str]:
    return [KIND.value, "--resume", chat_id]
