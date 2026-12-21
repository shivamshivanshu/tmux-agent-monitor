from __future__ import annotations

import os
import subprocess
import tempfile

from monitor.schedule import WATCH
from tests.support import CLI, TmuxTest, eventually


class PlatformTest(TmuxTest):
    def test_versions_and_monitor_capability(self) -> None:
        generation = self.s.run("display", "-p", "#{pane_output_generation}")
        supported = generation.isdigit() and "-B" in self.s.run("list-commands", "set-hook")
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
        self.assertIn("0/1 session monitors", self.s.cli("doctor"))
        epoch = self.s.run("show", "-sv", "@am_epoch")
        self.s.run("set-hook", "-t", "$0", "-B", WATCH, "display " + epoch)
        self.assertIn("missing or stale monitor on $0", self.s.cli("doctor"))
        self.assertIn("display " + epoch, self.s.run("show", "-v", "-t", "$0", "@am_watch"))

    def test_pty_and_live_capture_during_copy(self) -> None:
        frame = self.s.agent("codex", "first line")
        client = self.s.attach()
        self.assertEqual(self.s.run("list-clients", "-F", "#{client_name}"), client.name)
        self.s.run("copy-mode", "-t", "%0")
        frame.write_text("new frame")
        eventually(lambda: "new frame" in self.s.run("capture-pane", "-pt", "%0"))
        self.assertIn("first line", self.s.run("capture-pane", "-pMt", "%0"))
