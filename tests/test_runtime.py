import json
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from monitor.install import bindings
from monitor.tmux import Server
from tests.support import CLI, ROOT, Scratch, TmuxTest

OPTION = "@agent-monitor-python"
HOOK = CLI.with_name("agent-monitor-hook")
DISPATCH = ROOT / "plugins/claude/hooks/dispatch.sh"


class RuntimeTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        self.calls = self.s.home / "calls"
        self.recorder = self.s.home / "Python 3.14"
        self.recorder.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$@" >> "$HOME/calls"\n'
            f'exec {shlex.quote(sys.executable)} "$@"\n')
        self.recorder.chmod(0o700)
        self.s.env.update(PATH=f"{self.s.home}:{self.s.env['PATH']}",
                          TMUX=self.s.run("display", "-p", "#{socket_path},#{pid},-1"),
                          TMUX_AGENT_MONITOR_DIR=str(ROOT), CLAUDE_NOTIFY_TOAST_VIA="hook-output")
        self.s.run("set", "-g", OPTION, str(self.recorder))

    def invoke(self, *args: str | Path, payload: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(args, env=self.s.env, text=True, input=payload, capture_output=True, timeout=15)

    def test_selection_and_reconfiguration(self) -> None:
        result = self.invoke(CLI, "doctor")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Python {sys.version.split()[0]} ({sys.executable})", result.stdout)
        self.assertEqual(self.calls.read_text().splitlines(), ["-IS", str(CLI.with_name("entry.py")), "cli", "doctor"])
        self.calls.unlink()
        self.s.run("set", "-g", OPTION, self.recorder.name)
        self.s.cli("doctor")
        self.assertTrue(self.calls.exists())
        self.calls.unlink()
        for args in (("-g", OPTION, ""), ("-gu", OPTION)):
            self.s.run("set", *args)
            self.s.cli("doctor")
            self.assertFalse(self.calls.exists())

    def test_external_launcher_symlink(self) -> None:
        checkout = self.s.home / "plugin checkout"
        checkout.symlink_to(ROOT)
        alias = self.s.home / CLI.name
        alias.symlink_to("plugin checkout/bin/agent-monitor")
        result = self.invoke(alias, "doctor")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(sys.executable, result.stdout)

    def test_explicit_socket_wins_after_global_options(self) -> None:
        other = Scratch()
        self.addCleanup(other.close)
        other.start()
        other.run("set", "-g", OPTION, "missing-interpreter")
        for args in (("-S", self.s.socket), ("-S" + self.s.socket,), ("-S=" + self.s.socket,)):
            with self.subTest(args=args):
                self.s.env["TMUX"] = other.run("display", "-p", "#{socket_path},#{pid},0")
                result = self.invoke(CLI, "-S", other.socket, "--server", "1", "--epoch=old", *args, "list")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.calls.exists())
                self.calls.unlink()

    def test_stale_malformed_and_failed_lookups(self) -> None:
        pid = self.s.run("display", "-p", "#{pid}")
        alias = self.s.home / "alias"
        alias.symlink_to(self.s.socket)
        for tmux in (f"{self.s.socket},1,0", f"{self.s.socket},{pid},x", f"{alias},{pid},0",
                     f"{self.s.home}/missing,{pid},0"):
            with self.subTest(tmux=tmux):
                self.s.env["TMUX"] = tmux
                result = self.invoke(CLI, "--help")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(OPTION, result.stderr)
                self.assertFalse(self.calls.exists())
                self.assert_quiet_hooks()

    def test_stalled_tmux_does_not_hold_hook_output_open(self) -> None:
        if not (shutil.which("timeout") or shutil.which("gtimeout")):
            self.skipTest("no timeout utility")
        path = str(self.s.home / "stalled")
        with socket.socket(socket.AF_UNIX) as stalled:
            stalled.bind(path)
            stalled.listen()
            self.s.env["TMUX"] = f"{path},1,0"
            result = subprocess.run(["sh", DISPATCH], env=self.s.env, input=b"{}",
                                    capture_output=True, timeout=4, check=True)
        self.assertEqual((result.stdout, result.stderr), (b"", b""))

    def assert_quiet_hooks(self) -> None:
        for command in (("sh", DISPATCH), ("python3", "-IS", HOOK)):
            result = self.invoke(*command, payload='{"message":"private"}')
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_unusable_interpreters_and_literal_arguments(self) -> None:
        missing = self.s.home / "missing"
        blocked = self.s.home / "blocked"
        blocked.touch()
        for setting in (str(missing), str(blocked), "./python3", "python3 -E",
                        f"{self.recorder} $(touch {missing})", str(self.recorder) + "\n"):
            with self.subTest(setting=setting):
                self.s.run("set", "-g", OPTION, setting)
                result = self.invoke(CLI, "--help")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("3.14+", result.stderr)
                self.assertIn(OPTION, result.stderr)
                self.assertFalse(missing.exists())
                self.assertFalse(self.calls.exists())
                self.assert_quiet_hooks()

    def test_wrong_executable_cannot_print_hook_arguments(self) -> None:
        self.s.run("set", "-g", OPTION, "/bin/echo")
        self.assert_quiet_hooks()

    def test_old_interpreter_rejected_before_import(self) -> None:
        old = Path("/usr/bin/python3")
        check = "import sys; sys.exit(sys.version_info >= (3, 14))"
        if not old.exists() or self.invoke(old, "-IS", "-c", check).returncode:
            self.skipTest("no older system Python")
        self.s.run("set", "-g", OPTION, str(old))
        result = self.invoke(CLI, "doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("3.14+", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assert_quiet_hooks()
        version = self.invoke(old, "-IS", "-c", "import sys; print(sys.version.split()[0])").stdout.strip()
        for args in ((ROOT / "agent-monitor.tmux",), (CLI, "install")):
            result = self.invoke(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"Python {version}", result.stderr)
            self.assertIn(OPTION, result.stderr)
        self.assertEqual(self.s.run("show", "-sqv", "@am_epoch"), "")

    def test_broken_curses_disables_only_ui_bindings(self) -> None:
        (self.s.home / "curses.py").write_text("raise ImportError('missing shared library')\n")
        self.s.env["PYTHONPATH"] = str(self.s.home)
        result = self.invoke(sys.executable, "-S", CLI.with_name("entry.py"), "cli", "install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.s.wait_for_bootstrap()
        self.assertIn("curses", self.s.cli("doctor"))
        self.assertEqual(self.s.run("show", "-sqv", "@am_session_side"), "")
        keys = bindings(Server.connect(self.s.socket))
        self.assertEqual({key for key, cmd in keys.items() if "agent-monitor" in cmd}, set("AJKQ"))
        self.assertNotIn("agent-monitor", self.s.run("show-hooks", "-g", "client-resized"))

    def test_tpm_failure_and_live_launch_shell(self) -> None:
        broken = self.s.home / "broken"
        broken.write_text("#!/bin/sh\nexit 42\n")
        broken.chmod(0o700)
        for interpreter in ("missing-interpreter", str(broken), "/bin/true"):
            with self.subTest(interpreter=interpreter):
                self.s.run("set", "-g", OPTION, interpreter)
                for command in ((ROOT / "agent-monitor.tmux",), (CLI, "-S", self.s.socket, "install")):
                    result = self.invoke(*command)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("3.14+", result.stderr)
                self.assertIn("3.14+", self.s.run("show-messages"))
                self.s.run("respawn-pane", "-kt", "%0", str(CLI.with_name("agent-monitor-launch")), "invalid", "0")
                self.s.capture_until("%0", OPTION)
                self.s.run("send-keys", "-t", "%0", "echo SHELL-$$", "Enter")
                self.s.capture_until("%0", "SHELL-" + self.s.run("display", "-p", "#{pane_pid}"))

    def test_cached_and_current_dispatchers_select_runtime_and_preserve_stdin(self) -> None:
        for command in (("python3", "-IS", HOOK), ("sh", DISPATCH)):
            result = self.invoke(*command, payload='{"message":"Approve?"}')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Approve?", json.loads(result.stdout)["terminalSequence"])
            self.assertIn("hook", self.calls.read_text().splitlines())
            self.calls.unlink()

    def test_worker_probe_and_dispatch_with_broken_default(self) -> None:
        broken = self.s.home / "python3"
        broken.write_text("#!/bin/sh\nexit 42\n")
        broken.chmod(0o700)
        self.s.run("set-environment", "-g", "PATH", self.s.env["PATH"])
        result = self.invoke(CLI, "doctor", "--probe")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("isolated probe passed", result.stdout)
        self.assertEqual(self.s.run("show", "-gqv", OPTION), str(self.recorder))
        self.assertEqual(self.s.run("show", "-sqv", "@am_epoch"), "")
        self.s.cli("install")
        self.s.wait_for_bootstrap()
        self.assertIn("worker", self.calls.read_text().splitlines())
        self.s.cli("disable")
        result = self.invoke("sh", DISPATCH, payload='{"message":"Approve?"}')
        self.assertIn("Approve?", json.loads(result.stdout)["terminalSequence"])

    def test_missing_global_arguments_reach_argparse(self) -> None:
        for option in ("-S", "--server", "--epoch"):
            result = self.invoke(CLI, option)
            self.assertEqual(result.returncode, 2)
            self.assertIn("expected one argument", result.stderr)
            self.assertNotIn("shift", result.stderr)

    def test_command_and_action_suggestions(self) -> None:
        for args, expected in ((("docto",), "doctor"), (("jump", "previou"), "previous")):
            result = self.invoke(CLI, *args)
            self.assertEqual(result.returncode, 2)
            self.assertIn(f"maybe you meant '{expected}'", result.stderr)
