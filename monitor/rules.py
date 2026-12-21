"""Screen rules v1. Only the current control region can produce a match."""

import re

from .agents import AGENTS
from .model import MAX_FRAME, Evidence, Identity, Phase, Screen

_VIEWER = re.compile(
    r"(?:ctrl\+o to (?:collapse|return)|esc (?:to )?(?:exit|close|return)|"
    r"to (?:exit|close) (?:transcript|help)|esc to go back|q to quit)"
)
_PROMPTS = "|".join(re.escape(agent.PROMPT) for agent in AGENTS.values())
_PROMPT_GAP = re.compile(rf"^({_PROMPTS})\s+")
_OPTION = re.compile(rf"(?:(?:{_PROMPTS}) )?\d{{1,2}}\. .+")


def classify(identity: Identity, screen: Screen) -> Evidence:
    if len(screen.text) > MAX_FRAME or len(screen.text.encode(errors="replace")) > MAX_FRAME:
        return Evidence(Phase.UNKNOWN, "overflow")
    rules = AGENTS[identity.kind]
    rows = screen.text.rstrip().split("\n")[-32:]
    lines = [
        _PROMPT_GAP.sub(r"\1 ", line.casefold())
        for row in rows if (line := row.strip(" │┃\r\t\xa0"))
    ]
    if not lines or any("\x1b" in line or "\ufffd" in line for line in lines):
        return Evidence(Phase.UNKNOWN, "incomplete")
    if _VIEWER.search(lines[-1]):
        return Evidence(Phase.UNKNOWN, "viewer")

    active = rules.footer(lines)
    if active.phase == Phase.WORKING:
        return active

    # A prompt below a numbered choice makes that choice part of history.
    for index in reversed(range(len(lines))):
        line = lines[index]
        if line == rules.PROMPT or line.startswith(rules.PROMPT + " "):
            if _OPTION.fullmatch(line):
                while index and _OPTION.fullmatch(lines[index - 1]):
                    index -= 1
                start = index
                while start and not (lines[start - 1].startswith(rules.PROMPT)
                                     or _OPTION.fullmatch(lines[start - 1])):
                    start -= 1
                heading = " ".join(lines[start:index])
                controls = lines[-1]
                if reason := rules.dialog(heading, controls):
                    return Evidence(Phase.WAITING, reason.value)
                return Evidence(Phase.UNKNOWN, "partial-choice")
            return rules.composer(lines[:index], lines[index:])
    return active
