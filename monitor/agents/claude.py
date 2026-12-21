import re

from ..model import Event, Evidence, Kind, Phase, WaitReason

KIND: Kind = Kind.CLAUDE
ATTENTION_EVENT: Event = Event.NOTIFY
NOTIFICATION_TYPES: dict[str, WaitReason] = {
    "permission_prompt": WaitReason.PERMISSION,
    "elicitation_dialog": WaitReason.QUESTION,
}

PROMPT: str = "❯"
_INTERRUPT = re.compile(r"^(?:esc to interrupt|[✢✳✶✻✽·✦✷] .{1,120}esc to interrupt)")
_SPINNER = re.compile(r"^[✢✳✶✻✽✦✷] [\w -]{1,48}(?:…|\.\.\.)(?: \(.{1,120}\))?$")
_SEPARATOR = re.compile(r"[─━]{4,}")
_LABELED = re.compile(r"─{4,} [^\s─](?:[^─]{0,78}[^\s─])? ─+")
_MODEL = re.compile(r"\b(?:opus|sonnet|haiku)\b")
_PERMISSION = re.compile(r"\b(?:do you trust|trust this|grant (?:these |this )?(?:permissions?|access))\b")
_APPROVAL = re.compile(r"\b(?:want to |like to )(?:proceed|run|edit|approve|make (?:the )?changes)\b")


def dialog(heading: str, controls: str) -> WaitReason | None:
    if not any(text in controls for text in ("esc to cancel", "enter to select", "enter to confirm",
                                             "enter to submit")):
        return None
    before, mark, after = heading.rpartition("?")
    question = before.rpartition("?")[-1]
    if _PERMISSION.search(question):
        return WaitReason.PERMISSION
    if any(text in question or text in after for text in ("elicitation", "requests input")):
        return WaitReason.QUESTION
    if not mark:
        return None
    if "enter to confirm" in controls or _APPROVAL.search(question):
        return WaitReason.APPROVAL
    if "enter to select" in controls or "enter to submit" in controls:
        return WaitReason.QUESTION
    return WaitReason.GENERIC


def footer(lines: list[str]) -> Evidence:
    if any(_INTERRUPT.match(line) for line in lines[-2:]):
        return Evidence(Phase.WORKING, "interrupt")
    return Evidence(Phase.UNKNOWN, "unmatched")


def composer(before: list[str], prompt: list[str]) -> Evidence:
    if not before or not 2 <= len(prompt) <= 5:
        return Evidence(Phase.UNKNOWN, "partial-prompt")
    if _LABELED.fullmatch(before[-1]):
        if not (
            len(prompt) == 4 and re.fullmatch(r"─{4,}", prompt[1])
            and _MODEL.search(prompt[2]) and "%" in prompt[2] and "shift+tab" in prompt[3]
        ):
            return Evidence(Phase.UNKNOWN, "partial-prompt")
    elif not _SEPARATOR.fullmatch(before[-1]) or not _SEPARATOR.fullmatch(prompt[1]):
        return Evidence(Phase.UNKNOWN, "partial-prompt")
    if any(_INTERRUPT.match(line) for line in prompt[2:]):
        return Evidence(Phase.WORKING, "interrupt")
    if len(before) >= 2 and _SPINNER.fullmatch(before[-2]):
        return Evidence(Phase.WORKING, "spinner")
    return Evidence(Phase.IDLE, "prompt")


def is_headless(flags: list[str]) -> bool:
    return any(arg in ("-p", "--print") or arg.startswith("--print=") for arg in flags)


def resume_command(chat_id: str) -> list[str]:
    return [KIND.value, "--resume", chat_id]
