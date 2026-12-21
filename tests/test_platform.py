from __future__ import annotations

import os
import subprocess
import tempfile
from unittest.mock import patch

from monitor import install, probe, schedule
from monitor.tmux import Server, TmuxError
from tests.support import CLI, TmuxTest, eventually


class PlatformTest(TmuxTest):
    def supports_monitors(self) -> bool:
        generation = self.s.run("display", "-p", "#{pane_output_generation}")
        return generation.isdigit() and "-B" in self.s.run("list-commands", "set-hook")

    def test_versions_and_monitor_capability(self) -> None:
        supported = self.supports_monitors()
        self.s.cli("install")
        self.assertEqual(self.s.run("show", "-sv", "@am_backend"), "monitor" if supported else "poll")

    def test_probe_ignores_inherited_server_and_cleans_up(self) -> None:
        pid = self.s.run("display", "-p", "#{pid}")
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            env = dict(self.s.env, TMUX=f"{self.s.socket},{pid},0", TMUX_PANE="%0", TMPDIR=tmp)
            out = subprocess.run([str(CLI), "doctor", "--probe"], env=env, capture_output=True,
                                 text=True, timeout=15)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("isolated probe passed", out.stdout)
            self.assertFalse(os.listdir(tmp))
            self.assertEqual(self.s.run("show", "-sqv", "@am_epoch"), "")
            self.assertEqual(self.s.run("display", "-p", "#{pid}"), pid)
            invalid = subprocess.run([str(CLI), "-S", self.s.socket, "doctor", "--probe"],
                                     env=env, capture_output=True, text=True, timeout=3)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn("omit -S", invalid.stderr)

    def test_probe_rejects_a_wakeup_without_reconciliation(self) -> None:
        if not self.supports_monitors():
            self.s.run("set", "-s", "@am_backend", "poll", ";", "set", "-s", "@am_last_scan", "1",
                       ";", "set", "-s", "@am_periodic", "first",
                       ";", "run-shell", "-bC", "-d", "0.5", "set -s @am_periodic second")
            with patch.object(probe.install, "install"), self.assertRaisesRegex(TmuxError, "polling recovery"):
                probe.check_backend(Server.connect(self.s.socket), "%0")
            self.assertEqual("second", self.s.run("show", "-sv", "@am_periodic"))
            return

        dispatch = schedule.dispatch

        def broken(server: Server, monitor: bool = False) -> str:
            if monitor:
                return "set -s @neverqueued " + server.epoch
            return dispatch(server)

        with patch.object(schedule, "dispatch", broken), self.assertRaisesRegex(TmuxError, "output monitor delivery"):
            probe.probe()

    def test_probe_requires_real_output(self) -> None:
        if not self.supports_monitors():
            return
        self.s.run("respawn-pane", "-k", "stty -echo; printf ready; while read word; do :; done")
        with self.assertRaisesRegex(TmuxError, "output monitor delivery"):
            probe.exercise(Server.connect(self.s.socket))

    def test_reload_from_another_checkout_replaces_the_old_watcher(self) -> None:
        if not self.supports_monitors():
            return
        with patch.object(schedule, "CLI", str(CLI.parent) + "/./agent-monitor"):
            install.install(Server.connect(self.s.socket))
        self.s.cli("install")
        self.assertIn("1/1 session monitors", self.s.cli("doctor"))

    def test_doctor_handles_version_failure_and_timeout(self) -> None:
        server = Server.connect(self.s.socket)
        command = ["tmux", "-V"]
        for error in (subprocess.CalledProcessError(1, command), subprocess.TimeoutExpired(command, 0.3)):
            with self.subTest(error=error), patch.object(install, "manifest", return_value={}):
                with patch.object(subprocess, "run", side_effect=error), self.assertRaises(TmuxError):
                    install.doctor(server)

    def test_doctor_reports_inherited_watcher_conflict(self) -> None:
        if not self.supports_monitors():
            return
        self.s.run("set-hook", "-g", "-B", schedule.WATCH, "display custom")
        self.s.cli("install")
        self.assertIn("conflicting @am_watch on $0", self.s.cli("doctor"))
        self.s.cli("disable")
        self.assertEqual("display custom", self.s.run("show", "-gv", "@am_watch"))

    def test_doctor_reports_missing_bindings_and_hooks_without_repairing(self) -> None:
        self.s.cli("install")
        self.s.run("unbind", "B", ";", "set-hook", "-gu", "client-attached[7941]")
        status = self.s.cli("doctor")
        self.assertIn("7/8 keys", status)
        self.assertIn("missing bindings or hooks", status)
        self.assertNotIn("client-attached[7941]", self.s.run("show-hooks", "-g"))

    def test_doctor_requires_live_monitor_and_owned_command(self) -> None:
        self.s.cli("install")
        if self.s.run("show", "-sv", "@am_backend") == "poll":
            self.assertIn("polling", self.s.cli("doctor"))
            return
        self.assertIn("1/1 session monitors", self.s.cli("doctor"))
        self.s.run("set-hook", "-u", "-t", "$0", "-B", "@am_watch")
        self.assertTrue(self.s.run("show", "-v", "-t", "$0", "@am_watch"))
        status = self.s.cli("doctor")
        self.assertIn("0/1 session monitors", status)
        self.assertIn("missing or stale monitor on $0, reload", status)
        self.s.cli("install")
        self.assertIn("1/1 session monitors", self.s.cli("doctor"))
        custom = "display " + self.s.run("show", "-sv", "@am_epoch")
        self.s.run("set-hook", "-t", "$0", "-B", schedule.WATCH, custom)
        for action in ("doctor", "install", "disable"):
            status = self.s.cli(action)
            if action == "doctor":
                self.assertIn("0/1 session monitors", status)
                self.assertIn("conflicting @am_watch on $0", status)
                self.assertIn("resolve the conflict before", status)
            self.assertEqual(custom, self.s.run("show", "-v", "-t", "$0", "@am_watch"))

    def test_pty_and_live_capture_during_copy(self) -> None:
        frame = self.s.agent("codex", "first line")
        client = self.s.attach()
        self.assertEqual(self.s.run("list-clients", "-F", "#{client_name}"), client.name)
        self.s.run("copy-mode", "-t", "%0")
        frame.write_text("new frame")
        eventually(lambda: "new frame" in self.s.run("capture-pane", "-pt", "%0"))
        self.assertIn("first line", self.s.run("capture-pane", "-pMt", "%0"))
