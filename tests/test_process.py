from __future__ import annotations

import os
import sys
from dataclasses import replace
from unittest import TestCase

from monitor.inventory import read
from monitor.model import Absent, Alias, Identity, Kind, PaneRef, Unknown
from monitor.process import Process, identify, parse_stat, recognize, snapshot
from monitor.tmux import Server
from tests.support import TmuxTest


class ProcessTest(TestCase):
    def test_parentheses(self) -> None:
        line = "31 (x ) ( a) R 22 33 33 123 33 " + "0 " * 13 + "444 0"
        self.assertEqual(parse_stat(line), Process(31, 22, 33, "123", 33, "R", "444", "x ) ( a"))

    def test_exact_match_and_ancestry(self) -> None:
        tty = "null" if sys.platform == "darwin" else str(os.stat("/dev/null").st_rdev)
        ref = PaneRef("%0", (Alias("$0", "@0", 0),), 0, "/dev/null", 1, 80, 24, False, 0)
        shell = Process(1, 0, 1, tty, 2, "S", "100", "bash")
        child = Process(2, 1, 2, tty, 2, "S", "200", "codex")
        for name, args in [("codex", ["exec"]), ("claude", ["-p"]), ("ssh", ["codex"]),
                           ("codex", ["app-server"]), ("bash", ["-c", "claude"]),
                           ("codex", ["-C", ".", "e", "task"]), ("codex", ["--model", "gpt", "review"]),
                           ("nvim", ["claude"]), ("my-codex", [])]:
            other = recognize(replace(child, name=name), [name, *args])
            self.assertIsNone(other.kind)
        self.assertEqual(recognize(child, ["codex", "--model", "exec"]).kind, Kind.CODEX)
        renamed = recognize(replace(child, name="2.1.353"), ["claude"])
        self.assertIsInstance(identify(ref, {1: shell, 2: renamed}), Unknown)
        agent = recognize(child, ["codex"])
        owner = identify(ref, {1: shell, 2: agent})
        self.assertIsInstance(owner, Identity)
        self.assertTrue(identify(ref, {1: shell, 2: replace(agent, state="T")}).stopped)
        self.assertIsInstance(identify(ref, {1: replace(shell, foreground=1), 2: agent}), Absent)
        self.assertIsInstance(identify(ref, {}), Unknown)
        self.assertIsInstance(identify(ref, {1: shell, 2: replace(agent, state="Z")}), Absent)
        newer = identify(ref, {1: shell, 2: replace(agent, start="201")})
        self.assertNotEqual(owner.fingerprint, newer.fingerprint)
        tool = Process(3, 2, 3, tty, 3, "S", "300", "tool")
        self.assertEqual(owner, identify(ref, {1: replace(shell, foreground=3), 2: agent, 3: tool}))


class LiveProcessTest(TmuxTest):
    def test_interpreter_position(self) -> None:
        self.s.agent("claude.js", "ready")
        panes = read(Server.connect(self.s.socket))
        self.assertEqual(identify(panes[0], snapshot(panes)).kind, Kind.CLAUDE)
