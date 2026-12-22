import calendar
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from monitor import darwin
from monitor.inventory import read
from monitor.model import Absent, Alias, Identity, Kind, PaneRef, Unknown
from monitor.process import (
    UNREADABLE,
    Process,
    bsd_snapshot,
    candidates_by_root,
    darwin_process,
    hook_flags,
    identify,
    parse_stat,
    recognize,
    reporter,
    root_key,
    snapshot,
    start_text,
    with_arguments,
)
from monitor.tmux import Server
from tests.support import TmuxTest, eventually


class ProcessTest(TestCase):
    def test_parentheses(self) -> None:
        line = "31 (x ) ( a) R 22 33 33 123 33 " + "0 " * 13 + "444 0"
        self.assertEqual(parse_stat(line), Process(31, 22, 33, "123", 33, "R", "444", "x ) ( a"))

    def test_reporter_snapshot_limits_terminal_and_uid(self) -> None:
        uid = os.getuid()
        line = " 11 10 11 11 ttys004 S Tue Dec 22 00:00:00 2026 codex   "
        data = f"{uid}{line}\n{uid + 1}{line.replace('11', '12')}\n"
        with (patch("monitor.process.subprocess.run") as run,
              patch("monitor.process.with_arguments", side_effect=lambda proc: recognize(proc, [proc.name]))):
            run.return_value.stdout = data.encode()
            owners = bsd_snapshot(tty="/dev/ttys004")
        self.assertEqual(run.call_args.args[0][1:3], ["-t", "/dev/ttys004"])
        self.assertNotIn("args", run.call_args.args[0][-1])
        self.assertEqual(list(owners), [11])
        self.assertEqual(owners[11].kind, Kind.CODEX)

    def test_macos_scan_limits_ps_to_live_panes_and_recovers_from_detach(self) -> None:
        first = PaneRef("%0", (), 0, "/dev/ttys003", 10, 80, 24, False)
        second = replace(first, pane="%1", root=12, tty="/dev/ttys004")
        dead = replace(first, pane="%2", dead=True)
        with patch.object(sys, "platform", "darwin"), patch("monitor.process.bsd_snapshot") as ps:
            self.assertEqual(snapshot([dead]), {})
            ps.assert_not_called()
            snapshot([first, dead, second])
            ps.assert_called_once_with(tty="/dev/ttys003,/dev/ttys004")
            survivor = Process(10, 1, 10, "ttys003", 10, "S", "100", "codex")
            ps.side_effect = [subprocess.CalledProcessError(1, "ps"), {10: survivor}]
            self.assertEqual(snapshot([first, second]), {10: survivor})
            ps.assert_called_with()

    def test_hook_flags_require_a_stable_nearest_launcher(self) -> None:
        hook = Process(30, 20, 30, "0", -1, "S", "300", "agent-monitor")
        shell = replace(hook, pid=20, parent=10, name="dash")
        agent = replace(hook, pid=10, parent=1, name="codex")
        args = [["/bin/sh", "agent-monitor", "--am-hook"], ["sh", "-lc", "dispatch"], ["codex", "--approve-for-me"]]
        with (patch.object(sys, "platform", "linux"), patch("monitor.process.os.getppid", return_value=30),
              patch("monitor.process.linux_stat") as stat, patch("monitor.process.linux_arguments") as read):
            for current, expected in [(agent, ["--approve-for-me"]), (replace(agent, start="301"), [])]:
                stat.side_effect = [hook, hook, shell, shell, agent, current]
                read.side_effect = args
                self.assertEqual(hook_flags(Kind.CODEX), expected)
            stat.side_effect = [hook, hook, replace(shell, name="claude"), replace(shell, name="claude")]
            read.side_effect = [args[0], ["claude", "--approve-for-me"]]
            self.assertEqual(hook_flags(Kind.CODEX), [])
            stat.side_effect = PermissionError
            self.assertEqual(hook_flags(Kind.CODEX), [])

    def test_exact_match_and_ancestry(self) -> None:
        tty = "null" if sys.platform == "darwin" else str(os.stat("/dev/null").st_rdev)
        ref = PaneRef("%0", (Alias("$0", "@0", 0),), 0, "/dev/null", 1, 80, 24, False)
        shell = Process(1, 0, 1, tty, 2, "S", "100", "bash")
        child = Process(2, 1, 2, tty, 2, "S", "200", "codex")
        for name, args in [("codex", ["exec"]), ("claude", ["-p"]), ("ssh", ["codex"]),
                           ("codex", ["app-server"]), ("bash", ["-c", "claude"]),
                           ("codex", ["-C", ".", "e", "task"]), ("codex", ["--model", "gpt", "review"]),
                           ("nvim", ["claude"]), ("my-codex", [])]:
            other = recognize(replace(child, name=name), [name, *args])
            self.assertIsNone(other.kind)
        self.assertEqual(recognize(child, ["codex", "--model", "exec"]).kind, Kind.CODEX)
        self.assertEqual(recognize(child, ["codex", "-p", "review"]).kind, Kind.CODEX)
        self.assertTrue(recognize(replace(child, name="claude"), ["claude", "-p", "review"]).headless)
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

    def test_versioned_claude_requires_matching_macos_executable(self) -> None:
        ref = PaneRef("%0", (), 0, "/dev/ttys003", 10, 80, 24, False)
        version = "2.1.354"
        binary = Path.home() / ".local/share/claude/versions" / version
        proc = Process(10, 1, 10, "ttys003", 10, "S", "200", version)
        with patch.object(sys, "platform", "darwin"), patch("monitor.darwin.executable") as path:
            path.return_value = binary
            owner = identify(ref, {10: recognize(proc, ["claude"])})
            path.assert_called_once_with(10)
            self.assertIsInstance(owner, Identity)
            self.assertEqual(owner.kind, Kind.CLAUDE)
            headless = recognize(proc, ["claude", "-p"])
            self.assertTrue(headless.headless)
            self.assertEqual(identify(ref, {10: headless}), Absent("no-foreground-agent"))
            for other in (None, Path("/tmp") / version, binary.with_name("2.1.355")):
                with self.subTest(executable=other):
                    path.return_value = other
                    owner = identify(ref, {10: recognize(proc, ["claude"])})
                    self.assertEqual(owner, Unknown("unverified-launcher"))

    def test_detached_hook_rejects_unverified_versioned_intermediary(self) -> None:
        ref = PaneRef("%0", (), 0, "/dev/ttys003", 10, 80, 24, False)
        agent = Process(10, 1, 10, "ttys003", 10, "S", "100", "claude")
        child = Process(20, 10, 20, "??", -1, "S", "200", "2.1.354")
        hook = Process(30, 20, 20, "??", -1, "S", "300", "sh")
        processes = {10: recognize(agent, ["claude"]), 20: replace(child, name="sh"), 30: hook}
        with (patch.object(sys, "platform", "darwin"), patch("monitor.process.os.getppid", return_value=30),
              patch("monitor.darwin.executable", return_value=None),
              patch("monitor.process.darwin_process", side_effect=lambda pid, tty: processes.get(pid))):
            self.assertIsInstance(reporter(ref, Kind.CLAUDE), Identity)
            for intermediary in (recognize(child, ["claude", "-p", "subtask"]), None,
                                 replace(child, name="node", evidence=UNREADABLE)):
                with self.subTest(intermediary=intermediary):
                    processes[20] = intermediary
                    self.assertIsNone(reporter(ref, Kind.CLAUDE))

    def test_macos_arguments_follow_process_lifetime(self) -> None:
        started = calendar.timegm((2026, 12, 2, 3, 4, 5))
        self.assertEqual(start_text(started), "Wed Dec 2 03:04:05 2026")
        ref = PaneRef("%0", (), 0, "/dev/ttys003", 10, 80, 24, False)
        proc = Process(10, 1, 10, "ttys003", 10, "S", start_text(started), "codex")
        with patch.object(sys, "platform", "darwin"), patch("monitor.process.darwin") as system:
            system.info.return_value.start = started
            system.arguments.return_value = ["codex", "explain --help here"]
            self.assertEqual(with_arguments(proc).kind, Kind.CODEX)
            system.arguments.return_value = None
            unreadable = with_arguments(proc)
            self.assertEqual(identify(ref, {10: unreadable}), Unknown("unverified-launcher"))
            system.info.return_value.start = started + 1
            self.assertIsNone(with_arguments(proc))
            system.info.return_value = None
            self.assertIsNone(with_arguments(proc))
            system.arguments.reset_mock()
            for other in (replace(proc, name="vim"), replace(proc, state="Z")):
                self.assertEqual(with_arguments(other), other)
            system.arguments.assert_not_called()

    def test_kernel_argument_layout(self) -> None:
        count = (3).to_bytes(4, sys.byteorder)
        raw = count + b"/bin/a b\0\0\0codex\0\0explain -p\0HOME=/private\0"
        self.assertEqual(darwin.parse_arguments(raw), ["codex", "", "explain -p"])
        self.assertIsNone(darwin.parse_arguments(count + b"/bin/a\0codex\0cut"))

    def test_versioned_linux_process_does_not_probe_macos(self) -> None:
        proc = Process(10, 1, 10, "123", 10, "S", "200", "2.1.354")
        with patch.object(sys, "platform", "linux"), patch("monitor.darwin.executable") as path:
            self.assertIsNone(recognize(proc, ["claude"]).kind)
            path.assert_not_called()

    def test_macos_framework_python_scripts(self) -> None:
        ref = PaneRef("%0", (), 0, "/dev/ttys003", 10, 80, 24, False)
        listing = str(os.getuid()).encode() + b" 10 1 10 10 ttys003 S+ Mon Dec 21 21:00:00 2026 Python\n"
        exe = "/Library/Frameworks/Python.framework/Versions/3.15/Resources/Python.app/Contents/MacOS/Python"
        with (patch.object(sys, "platform", "darwin"), patch("monitor.process.subprocess.run") as ps,
              patch("monitor.process.darwin") as system):
            system.info.return_value.start = calendar.timegm((2026, 12, 21, 21, 0, 0))
            ps.return_value.stdout = listing
            for script, expected in [("claude.js", Kind.CLAUDE), ("codex", Kind.CODEX)]:
                system.arguments.return_value = [exe, "/tmp/with space/" + script, "/tmp/frame"]
                owner = identify(ref, snapshot([ref]))
                self.assertIsInstance(owner, Identity)
                self.assertEqual(owner.kind, expected)
            for args in (["-c", "claude"], ["other.py", "codex"], ["claude", "-p"], ["codex", "exec"]):
                system.arguments.return_value = [exe, *args]
                self.assertIsInstance(identify(ref, snapshot([ref])), Absent)
            ps.return_value.stdout = listing.replace(b"Python", b"PythonHelper")
            system.arguments.return_value = [exe, "/tmp/codex"]
            self.assertIsInstance(identify(ref, snapshot([ref])), Absent)

    def test_candidates_keep_ancestors_on_the_same_tty(self) -> None:
        tty = "null" if sys.platform == "darwin" else str(os.stat("/dev/null").st_rdev)
        ref = PaneRef("%0", (), 0, "/dev/null", 1, 80, 24, False)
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
    def test_quoted_flags_in_a_prompt_stay_interactive(self) -> None:
        script = self.s.home / "with space"
        script.mkdir()
        for kind, args, interactive in (
            ("codex", ["explain --help here"], True), ("claude", ["explain -p here"], True),
            ("claude", ["review"], True), ("codex", ["--help"], False), ("codex", ["exec", "x"], False),
            ("claude", ["-p", "x"], False), ("claude", ["mcp"], False),
        ):
            with self.subTest(kind=kind, args=args):
                agent = script / kind
                agent.write_text("import time; print('ready', flush=True); time.sleep(600)")
                self.s.respawn_agent("%0", sys.executable, str(agent), *args, ready="ready")
                ref, = read(Server.connect(self.s.socket))
                owner = identify(ref, snapshot([ref]))
                self.assertEqual(isinstance(owner, Identity), interactive, owner)

    @skipUnless(sys.platform == "darwin", "requires macOS process calls")
    def test_scan_and_hook_agree_on_identity_across_time_zones(self) -> None:
        self.s.agent("codex", "ready")
        ref, = read(Server.connect(self.s.socket))
        scanned = snapshot([ref])[ref.root]
        self.addCleanup(time.tzset)
        for zone in ("UTC", "Asia/Kolkata", "America/Chicago"):
            with patch.dict(os.environ, TZ=zone):
                time.tzset()
                self.assertEqual(root_key(darwin_process(ref.root, ref.tty)), root_key(scanned))
                self.assertEqual(root_key(snapshot([ref])[ref.root]), root_key(scanned))
        self.assertEqual(darwin_process(ref.root, ref.tty), replace(scanned, state="S"))

    @skipUnless(sys.platform == "darwin", "requires macOS proc_pidpath")
    def test_macos_executable_follows_launcher_symlink(self) -> None:
        binary = Path("/bin/sleep")
        launcher = self.s.home / "claude"
        launcher.symlink_to(binary)
        self.s.run("respawn-pane", "-k", str(launcher), "60")
        pid = int(self.s.run("display", "-p", "#{pane_pid}"))
        eventually(lambda: darwin.executable(pid) == binary)

    def test_interpreter_position(self) -> None:
        self.s.agent("claude.js", "ready")
        panes = read(Server.connect(self.s.socket))
        processes = snapshot(panes)
        owner = identify(panes[0], processes)
        self.assertIsInstance(owner, Identity, processes.get(panes[0].root))
        self.assertEqual(owner.kind, Kind.CLAUDE)
