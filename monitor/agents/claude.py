from ..model import Event, Kind, WaitReason

KIND: Kind = Kind.CLAUDE
ATTENTION_EVENT: Event = Event.NOTIFY
NOTIFICATION_TYPES: dict[str, WaitReason] = {
    "permission_prompt": WaitReason.PERMISSION,
    "elicitation_dialog": WaitReason.QUESTION,
}


def is_headless(flags: list[str]) -> bool:
    return any(arg in ("-p", "--print") or arg.startswith("--print=") for arg in flags)


def resume_command(chat_id: str) -> list[str]:
    return [KIND.value, "--resume", chat_id]
