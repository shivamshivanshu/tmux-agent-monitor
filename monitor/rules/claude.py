from __future__ import annotations

import re

from ..model import Evidence, Phase

PROMPT = "❯"
_INTERRUPT = re.compile(r"^(?:esc to interrupt|[✢✳✶✻✽·✦✷] .{1,120}esc to interrupt)")
_SPINNER = re.compile(r"^[✢✳✶✻✽✦✷] [\w -]{1,48}(?:…|\.\.\.)(?: \(.{1,120}\))?$")
_SEPARATOR = re.compile(r"[─━]{4,}")
_LABELED = re.compile(r"─{4,} [^\s─](?:[^─]{0,78}[^\s─])? ─+")
_MODEL = re.compile(r"\b(?:opus|sonnet|haiku)\b")


def dialog(heading: str, controls: str) -> bool:
    return ("?" in heading or "elicitation" in heading or "requests input" in heading) and (
        "esc to cancel" in controls or "enter to select" in controls
        or "enter to confirm" in controls or "enter to submit" in controls
    )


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
