from __future__ import annotations

import unittest

from monitor.model import Identity, Kind, Phase, Screen
from monitor.rules import classify

# Synthetic screens, based on local Codex 0.179.0 and Claude 2.1.353 UI strings.
CODEX_IDLE = "› Ask anything\n? for shortcuts"
CODEX_PROGRESS = "• Working (1s • esc to interrupt)"
CLAUDE_IDLE = "──────────\n❯\n──────────\n? for shortcuts"
CLAUDE_PROGRESS = "✻ Thinking… (esc to interrupt)"
PROMPTS = {Kind.CODEX: CODEX_IDLE, Kind.CLAUDE: CLAUDE_IDLE}
SPINNERS = {Kind.CODEX: CODEX_PROGRESS, Kind.CLAUDE: CLAUDE_PROGRESS}


def phase(kind: Kind, text: str) -> Phase:
    owner = Identity(kind, "a" * 32, 2, 2, "native")
    return classify(owner, Screen(text, "Permission requested · esc to interrupt")).phase


class Rules(unittest.TestCase):
    def test_dialog_wins_over_spinner_but_loses_to_newer_prompt(self) -> None:
        codex = "\n› 1. Yes, proceed (y)\n  2. No (esc)\nPress enter to confirm or esc to cancel"
        claude = "\n❯ 1. Yes\n  2. No\nEsc to cancel"
        for kind, dialog in (
            (Kind.CODEX, "Would you like to run the following command?" + codex),
            (Kind.CODEX, "Would you like to make the\nfollowing edits?\n• patch" + codex),
            (Kind.CODEX, "Trust this folder?\n  1. Yes\n› 2. No\nPress enter to continue"),
            (Kind.CODEX, "Which way?\n› 1. Left\n  2. Right\nEnter to submit answer"),
            (Kind.CLAUDE, "Do you want to proceed?" + claude),
            (Kind.CLAUDE, "MCP elicitation" + claude),
            (Kind.CLAUDE, "Which way?\n❯ 1. Left\n  2. Right\nEnter to select"),
        ):
            with self.subTest(dialog=dialog):
                live = SPINNERS[kind] + "\n" + dialog
                self.assertEqual(phase(kind, live), Phase.WAITING)
                self.assertEqual(phase(kind, live + "\n" + PROMPTS[kind]), Phase.IDLE)
                self.assertEqual(phase(kind, live.rsplit("\n", 1)[0]), Phase.UNKNOWN)
                self.assertEqual(phase(kind, live + "\nEsc to exit"), Phase.UNKNOWN)
                self.assertEqual(phase(kind, live + "\ntool output"), Phase.UNKNOWN)

    def test_active_progress_and_stale_quotes(self) -> None:
        for kind, prompt in PROMPTS.items():
            spinner = SPINNERS[kind]
            self.assertEqual(phase(kind, prompt), Phase.IDLE)
            self.assertEqual(phase(kind, prompt + "\n" + spinner), Phase.WORKING)
            self.assertEqual(phase(kind, spinner + "\n" + prompt), Phase.WORKING)
            self.assertEqual(phase(kind, "> " + spinner + "\n" + prompt), Phase.IDLE)
            self.assertEqual(phase(kind, spinner + "\nfinished\n" + prompt), Phase.IDLE)
            self.assertEqual(phase(kind, prompt + "\nctrl+o to collapse"), Phase.UNKNOWN)
        self.assertEqual(phase(Kind.CLAUDE, CLAUDE_IDLE + "\nesc to interrupt"), Phase.WORKING)
        self.assertEqual(phase(Kind.CLAUDE, CLAUDE_IDLE + "\n1 background task"), Phase.IDLE)
        self.assertEqual(phase(Kind.CODEX, CODEX_IDLE + "\n↑ edit last queued message"), Phase.WORKING)
        self.assertEqual(phase(Kind.CODEX, CODEX_IDLE + "\nEsc to exit"), Phase.UNKNOWN)

    def test_incomplete_and_unrecognized_frames(self) -> None:
        for kind, prompt in PROMPTS.items():
            for frame in ("", "Esc to cancel", "Press enter to confirm", "tool output",
                          "❯ 1. Yes\nEsc to cancel", "› 1. Yes\nPress enter to confirm",
                          CODEX_IDLE + "\ntool output", "› Ask", "›\ntool output", "› old prompt\ntool output", "──────────\n❯", "\x1b[2J" + prompt,
                          "x" * 65536 + "\n" + prompt):
                self.assertEqual(phase(kind, frame), Phase.UNKNOWN)
