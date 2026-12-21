from __future__ import annotations

import unittest

from monitor.model import Identity, Kind, Phase, Screen
from monitor.rules import classify

# Synthetic screens, based on local Codex 0.179.0 and Claude 2.1.353 UI strings.
CODEX_IDLE = "› Ask anything\n? for shortcuts"
CODEX_PROGRESS = "• Working (1s • esc to interrupt)"
CLAUDE_IDLE = "──────────\n❯\n──────────\n? for shortcuts"
CLAUDE_PROGRESS = "✻ Thinking… (esc to interrupt)"
CLAUDE_TOP = "─" * 101 + " project-source-dir ─"
DIVIDER = "─" * len(CLAUDE_TOP)
CLAUDE_STATUS = "Opus 4.7 · 33% context used"
CLAUDE_DECORATED = (
    f"{CLAUDE_TOP}\n❯\xa0Try 'fix the failing tests'\n{DIVIDER}\n"
    f"{CLAUDE_STATUS}\n⏵⏵ accept edits on (shift+tab to cycle)"
)
CODEX_STATUS = "gpt-5.5 high · 78% left · ~/project"
CODEX_BOXED = f"{DIVIDER}\n› Ask anything\n{DIVIDER}\n{CODEX_STATUS}"
COMPOSERS = {Kind.CLAUDE: CLAUDE_DECORATED, Kind.CODEX: CODEX_BOXED}
PROMPTS = {Kind.CODEX: CODEX_IDLE, Kind.CLAUDE: CLAUDE_IDLE}
SPINNERS = {Kind.CODEX: CODEX_PROGRESS, Kind.CLAUDE: CLAUDE_PROGRESS}


def phase(kind: Kind, text: str) -> Phase:
    owner = Identity(kind, "a" * 32, 2, 2, "native")
    return classify(owner, Screen(text)).phase


class Rules(unittest.TestCase):
    def test_reason_requires_a_current_dialog(self) -> None:
        codex = "\n› 1. Yes\n  2. No\nEnter to confirm"
        claude = "\n❯ 1. Yes\n  2. No\nEsc to cancel"
        for kind, dialog, reason in (
            (Kind.CODEX, "Would you like to run the following command?" + codex, "approval"),
            (Kind.CODEX, "Would you like to make the\nfollowing edits?" + codex, "approval"),
            (Kind.CODEX, "Would you like to grant these permissions?" + codex, "permission"),
            (Kind.CODEX, "Which way?\n› 1. Left\nEnter to submit answer", "question"),
            (Kind.CLAUDE, "Do you want to proceed?" + claude, "approval"),
            (Kind.CLAUDE, "Do you trust this folder?" + claude + " or Enter to confirm", "permission"),
            (Kind.CLAUDE, "MCP elicitation" + claude, "question"),
            (Kind.CLAUDE, "MCP elicitation: proceed?" + claude + " or Enter to confirm", "question"),
            (Kind.CLAUDE, "Which tests to run?" + claude + " or Enter to select", "question"),
            (Kind.CLAUDE, "Something else?" + claude, "generic"),
        ):
            with self.subTest(dialog=dialog):
                owner = Identity(kind, "a" * 32, 2, 2, "native")
                history = "Trust this folder?" + (codex if kind == Kind.CODEX else claude)
                live = history + "\n" + dialog
                evidence = classify(owner, Screen(live))
                self.assertEqual((evidence.phase, evidence.rule), (Phase.WAITING, reason))
                self.assertEqual(phase(kind, live + "\n" + PROMPTS[kind]), Phase.IDLE)
                self.assertEqual(phase(kind, live + "\n" + SPINNERS[kind]), Phase.WORKING)
                self.assertEqual(phase(kind, history + "\n" + dialog[dialog.index("\n"):]), Phase.UNKNOWN)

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
        for kind, prompt in (*PROMPTS.items(), *COMPOSERS.items()):
            spinner = SPINNERS[kind]
            self.assertEqual(phase(kind, prompt), Phase.IDLE)
            self.assertEqual(phase(kind, prompt + "\n" + spinner), Phase.WORKING)
            self.assertEqual(phase(kind, spinner + "\n" + prompt), Phase.WORKING)
            self.assertEqual(phase(kind, spinner + "\n\n" + prompt + "\n  "), Phase.WORKING)
            self.assertEqual(phase(kind, "> " + spinner + "\n" + prompt), Phase.IDLE)
            self.assertEqual(phase(kind, spinner + "\nfinished\n" + prompt), Phase.IDLE)
            self.assertEqual(phase(kind, prompt + "\nctrl+o to collapse"), Phase.UNKNOWN)
        self.assertEqual(phase(Kind.CLAUDE, "────\n❯\n────"), Phase.IDLE)
        self.assertEqual(phase(Kind.CODEX, "›"), Phase.IDLE)
        self.assertEqual(phase(Kind.CLAUDE, CLAUDE_IDLE + "\nesc to interrupt"), Phase.WORKING)
        self.assertEqual(phase(Kind.CLAUDE, CLAUDE_IDLE + "\n1 background task"), Phase.IDLE)
        self.assertEqual(phase(Kind.CODEX, CODEX_IDLE + "\n↑ edit last queued message"), Phase.WORKING)
        self.assertEqual(phase(Kind.CODEX, CODEX_IDLE + "\nEsc to exit"), Phase.UNKNOWN)

    def test_boxed_codex_requires_adjacent_queue_control(self) -> None:
        queue = f"{CODEX_PROGRESS}\n• Queued follow-up\n  Run the tests\n"
        control = "Shift+← edit last queued message\n"
        self.assertEqual(phase(Kind.CODEX, queue + control + CODEX_BOXED), Phase.WORKING)
        self.assertEqual(phase(Kind.CODEX, queue + control + "finished\n" + CODEX_BOXED), Phase.IDLE)
        self.assertEqual(phase(Kind.CODEX, queue + "> " + control + CODEX_BOXED), Phase.IDLE)

    def test_current_composer_variants(self) -> None:
        for model in ("Sonnet", "Haiku"):
            for label in ("a", "a" * 80, "a project"):
                frame = CLAUDE_DECORATED.replace("Opus", model).replace(CLAUDE_TOP, f"──── {label} ────")
                self.assertEqual(phase(Kind.CLAUDE, frame), Phase.IDLE)
        frame = CODEX_BOXED.replace("Ask anything", "Fix the tests") + "\n  ? for shortcuts"
        self.assertEqual(phase(Kind.CODEX, frame), Phase.IDLE)
        self.assertEqual(phase(Kind.CODEX, CODEX_PROGRESS + "\n" + frame), Phase.WORKING)
        self.assertEqual(phase(Kind.CODEX, frame + "\noutput"), Phase.UNKNOWN)

    def test_bottommost_controls_win(self) -> None:
        for kind, prompt in COMPOSERS.items():
            with self.subTest(kind=kind):
                chevron = "❯" if kind == Kind.CLAUDE else "›"
                dialog = f"Do you trust this folder?\n{chevron}\xa01. Yes\n  2. No\nEnter to confirm"
                self.assertEqual(phase(kind, prompt + "\n" + dialog), Phase.WAITING)
                self.assertEqual(phase(kind, dialog + "\n" + prompt), Phase.IDLE)
                self.assertEqual(phase(kind, prompt + "\ntool output"), Phase.UNKNOWN)
                self.assertEqual(phase(kind, prompt + "\n" + chevron + " draft"), Phase.UNKNOWN)

    def test_incomplete_current_composers(self) -> None:
        for kind, prompt in COMPOSERS.items():
            rows = prompt.splitlines()
            for index in range(len(rows)):
                frame = "\n".join(rows[:index] + rows[index + 1:])
                with self.subTest(kind=kind, missing=index):
                    self.assertEqual(phase(kind, frame), Phase.UNKNOWN)
                    self.assertEqual(phase(kind, SPINNERS[kind] + "\n" + frame), Phase.UNKNOWN)
            self.assertEqual(phase(kind, prompt.replace("%", "")), Phase.UNKNOWN)
        for top in ("─── label ────", "──── label", "────  ────", "──── a ──── b ────",
                    "──── " + "x" * 81 + " ────"):
            self.assertEqual(phase(Kind.CLAUDE, CLAUDE_DECORATED.replace(CLAUDE_TOP, top)), Phase.UNKNOWN)
        for frame in (CLAUDE_DECORATED.replace(DIVIDER, "───"),
                      CLAUDE_DECORATED.replace("Opus", "Other"),
                      CLAUDE_DECORATED.replace("shift+tab", "tab")):
            self.assertEqual(phase(Kind.CLAUDE, frame), Phase.UNKNOWN)
        for frame in (CODEX_BOXED.replace(DIVIDER, "───"), CODEX_BOXED.replace("gpt-", "other-"),
                      CODEX_BOXED.replace(CODEX_STATUS, "? for shortcuts"),
                      DIVIDER + "\n›", DIVIDER + "\n" + CODEX_IDLE):
            self.assertEqual(phase(Kind.CODEX, frame), Phase.UNKNOWN)

    def test_incomplete_and_unrecognized_frames(self) -> None:
        for kind, prompt in PROMPTS.items():
            for frame in ("", "Esc to cancel", "Press enter to confirm", "tool output",
                          "❯ 1. Yes\nEsc to cancel", "› 1. Yes\nPress enter to confirm",
                          CODEX_IDLE + "\ntool output", "› Ask", "›\ntool output", "› old prompt\ntool output", "──────────\n❯", "\x1b[2J" + prompt,
                          "x" * 65536 + "\n" + prompt):
                self.assertEqual(phase(kind, frame), Phase.UNKNOWN)
