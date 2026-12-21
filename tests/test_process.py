import os
import sys
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from monitor.inventory import read
from monitor.model import Absent, Alias, Identity, Kind, PaneRef, Unknown
from monitor.process import Process, bsd_snapshot, candidates_by_root, identify, parse_stat, recognize, snapshot
from monitor.tmux import Server
from tests.support import TmuxTest


class ProcessTest(TestCase):
    def test_parentheses(self) -> None:
        line = "31 (x ) ( a) R 22 33 33 123 33 " + "0 " * 13 + "444 0"
        self.assertEqual(parse_stat(line), Process(31, 22, 33, "123", 33, "R", "444", "x ) ( a"))

    @patch.object(sys, "platform", "darwin")
    def test_framework_python_script(self) -> None:
        proc = Process(1, 0, 1, "ttys001", 1, "S", "100", "Python")
        args = ["/opt/Python.app/Contents/MacOS/Python", "/example/codex"]
        self.assertEqual(recognize(proc, args).kind, Kind.CODEX)
        self.assertIsNone(recognize(replace(proc, name="PythonHelper"), args).kind)
        self.assertIsNone(recognize(proc, [args[0], "-c", args[1]]).kind)

    def test_reporter_snapshot_limits_terminal_and_uid(self) -> None:
        uid = os.getuid()
        line = " 11 10 11 11 ttys004 S Tue Dec 22 00:00:00 2026 codex codex"
        data = f"{uid}{line}\n{uid + 1}{line.replace('11', '12')}\n"
        with patch("monitor.process.subprocess.run") as run:
            run.return_value.stdout = data.encode()
            owners = bsd_snapshot(tty="/dev/ttys004")
        self.assertEqual(run.call_args.args[0][2:4], ["-t", "/dev/ttys004"])
        self.assertEqual(list(owners), [11])
        self.assertEqual(owners[11].kind, Kind.CODEX)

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

    def test_macos_framework_python_scripts(self) -> None:
        ref = PaneRef("%0", (), 0, "/dev/ttys003", 10, 80, 24, False, 0)
        prefix = str(os.getuid()).encode() + b" 10 1 10 10 ttys003 S+ Mon Dec 21 21:00:00 2026 Python "
        exe = b"/Library/Frameworks/Python.framework/Versions/3.15/Resources/Python.app/Contents/MacOS/Python "
        with patch.object(sys, "platform", "darwin"), patch("monitor.process.subprocess.run") as ps:
            for script, expected in [(b"claude.js", Kind.CLAUDE), (b"codex", Kind.CODEX)]:
                ps.return_value.stdout = prefix + exe + b"/tmp/scratch/" + script + b" /tmp/frame\n"
                owner = identify(ref, snapshot([ref]))
                self.assertIsInstance(owner, Identity)
                self.assertEqual(owner.kind, expected)
            for args in (b"-c claude", b"other.py codex", b"claude -p", b"codex exec"):
                ps.return_value.stdout = prefix + exe + args + b"\n"
                self.assertIsInstance(identify(ref, snapshot([ref])), Absent)

    def test_candidates_keep_ancestors_on_the_same_tty(self) -> None:
        tty = "null" if sys.platform == "darwin" else str(os.stat("/dev/null").st_rdev)
        ref = PaneRef("%0", (), 0, "/dev/null", 1, 80, 24, False, 0)
        processes = {
            1: Process(1, 0, 1, tty, 3, "S", "100", "bash"),
            2: Process(2, 1, 2, tty, 3, "S", "200", "codex", Kind.CODEX),
            3: Process(3, 2, 3, tty, 3, "S", "300", "tool"),
            4: Process(4, 1, 3, "other", 3, "S", "400", "claude", Kind.CLAUDE),
        }
        with patch("monitor.process.snapshot", return_value=processes):
            candidates = candidates_by_root([ref, replace(ref, root=4), replace(ref, root=5)])
        self.assertEqual(set(candidates[1]), {1, 2, 3})
        self.assertEqual(identify(ref, candidates[1]), identify(ref, processes))
        self.assertEqual(set(candidates[4]), {4})
        self.assertIsInstance(identify(replace(ref, root=5), candidates[5]), Unknown)


class LiveProcessTest(TmuxTest):
    def test_interpreter_position(self) -> None:
        self.s.agent("claude.js", "ready")
        panes = read(Server.connect(self.s.socket))
        processes = snapshot(panes)
        owner = identify(panes[0], processes)
        self.assertIsInstance(owner, Identity, processes.get(panes[0].root))
        self.assertEqual(owner.kind, Kind.CLAUDE)
