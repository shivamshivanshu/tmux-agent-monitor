from __future__ import annotations

import re

from ..model import Evidence, Phase, WaitReason

PROMPT = "›"
_SEPARATOR = re.compile(r"─{4,}")
_PROGRESS = re.compile(r"[•◦⠁-⣿] .{1,140}esc to interrupt\)?$")
_QUEUED = re.compile(r"^(?:(?:↑|up)(?: to)?|shift\+←) edit last queued message")
_PERMISSIONS = ("trust this folder?", "do you trust", "would you like to grant these permissions?")
_APPROVALS = ("would you like to run the following command?", "would you like to make the following edits?")


def dialog(heading: str, controls: str) -> WaitReason | None:
    if "?" in heading and ("to submit answer" in controls or "to add notes" in controls):
        return WaitReason.QUESTION
    if "enter to confirm" in controls or "enter to continue" in controls:
        permission = max(heading.rfind(text) for text in _PERMISSIONS)
        approval = max(heading.rfind(text) for text in _APPROVALS)
        if permission > approval:
            return WaitReason.PERMISSION
        if approval >= 0:
            return WaitReason.APPROVAL
    return None


def footer(lines: list[str]) -> Evidence:
    if lines and _PROGRESS.fullmatch(lines[-1]):
        return Evidence(Phase.WORKING, "progress")
    if any(_QUEUED.search(line) for line in lines[-2:]):
        return Evidence(Phase.WORKING, "queued")
    return Evidence(Phase.UNKNOWN, "unmatched")


def composer(before: list[str], prompt: list[str]) -> Evidence:
    top = before[-1] if before else ""
    bottom = prompt[1] if len(prompt) > 1 else ""
    if top.startswith(("─", "━")) or bottom.startswith(("─", "━")):
        if not (
            _SEPARATOR.fullmatch(top) and _SEPARATOR.fullmatch(bottom)
            and len(prompt) in (3, 4) and prompt[2].startswith("gpt-") and "%" in prompt[2]
            and (len(prompt) == 3 or "? for shortcuts" in prompt[3])
        ):
            return Evidence(Phase.UNKNOWN, "partial-prompt")
        progress = footer(before[-2:-1])
        return progress if progress.phase == Phase.WORKING else Evidence(Phase.IDLE, "prompt")

    if len(prompt) > 3:
        return Evidence(Phase.UNKNOWN, "partial-prompt")
    progress = footer(before)
    if progress.phase == Phase.WORKING:
        return progress
    if len(prompt) == 1 and prompt[0] != PROMPT:
        return Evidence(Phase.UNKNOWN, "partial-prompt")
    if not all(
        line.startswith(("? for shortcuts", "gpt-", "tab to queue"))
        or "context left" in line for line in prompt[1:]
    ):
        return Evidence(Phase.UNKNOWN, "partial-prompt")
    return Evidence(Phase.IDLE, "prompt")
