from __future__ import annotations

import subprocess
import sys

from monitor import install, inventory, scan, schedule
from monitor.picker import Picker
from monitor.tmux import Server, TmuxError
from tests.support import IDLE, WAIT, WORK, TmuxTest, eventually


class RecoveryTest(TmuxTest):
    def test_focus_and_copy_mode(self) -> None:
        self.s.run("set", "-s", "focus-events", "on")
        terminal = self.s.attach()
        server = Server.connect(self.s.socket)

        def viewed() -> bool:
            refs, _, clients = inventory.scan_inputs(server)
            return "%0" in scan.visible(server, refs, clients)

        terminal.send(b"\033[O")
        eventually(lambda: not viewed())
        terminal.send(b"\033[I")
        eventually(viewed)
        self.s.run("copy-mode", "-t", "%0")
        self.assertFalse(viewed())
        self.s.run("send-keys", "-t", "%0", "-X", "cancel")
        eventually(viewed)

    def test_reused_socket_and_crashed_writer(self) -> None:
        self.s.cli("install")
        old = Server.connect(self.s.socket)
        self.s.run("kill-server")
        eventually(lambda: subprocess.run([*self.s.cmd, "has-session"], env=self.s.env,
                                          stderr=subprocess.DEVNULL, timeout=1).returncode != 0)
        self.s.start()
        self.s.cli("install")
        current = self.s.run("show", "-sv", "@am_periodic")
        schedule.arm(old, "periodic", 99)
        with self.assertRaises(TmuxError):
            install.clean(old, reload=False)
        self.assertEqual(current, self.s.run("show", "-sv", "@am_periodic"))
        code = """
import sys, time
from monitor.tmux import Server, TmuxError
with Server.connect(sys.argv[1]).writer():
    print('locked', flush=True)
    time.sleep(8)
"""
        with subprocess.Popen([sys.executable, "-c", code, self.s.socket], env=self.s.env,
                              text=True, stdout=subprocess.PIPE) as worker:
            self.assertEqual(worker.stdout.readline().strip(), "locked")
            worker.kill()
        self.s.agent("codex", WAIT)
        self.s.cli("scan")
        self.assertEqual(self.s.run("display", "-p", "#{@am_mark}"), "W")

    def test_grouped_preview_keeps_alias_and_rejects_replacement(self) -> None:
        self.s.run("new", "-ds", "second", "sleep 600")
        self.s.run("link-window", "-s", "@0", "-t", "second:8")
        self.s.agent("codex", WORK)
        self.s.cli("install")
        self.s.attach()
        server = Server.connect(self.s.socket)
        eventually(lambda: self.s.run("display", "-p", "#{@am_R}") == "1")
        picker = Picker(server, inventory.clients(server)[0], "wide")
        picker.refresh()
        picker.key("\t")
        picker.refresh()
        picker.key("j")
        self.assertEqual(picker.selected.alias.session, "$1")
        picker.key("v")
        picker.refresh()
        self.assertEqual(picker.selected.alias.session, "$1")
        self.s.agent("codex", IDLE)
        picker.refresh()
        self.assertIsNone(picker.selected)
        self.assertFalse(picker.frame)
        self.assertFalse(picker.key("\n"))

    def test_lost_follow_does_not_block_monitor(self) -> None:
        frame = self.s.agent("codex", WORK)
        self.s.cli("install")
        eventually(lambda: self.s.run("display", "-p", "#{@am_mark}") == "R")
        eventually(lambda: not self.s.run("show", "-sqv", "@am_follow"))
        self.s.run("set", "-s", "@am_follow", "0_lost", ";", "set", "-s", "@am_due", "1")
        frame.write_text(IDLE)
        eventually(lambda: self.s.run("display", "-p", "#{@am_mark}") == "D", 5)

    def test_confirmation_outlives_deferred_sweep(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        frame = self.s.agent("codex", WORK)
        self.s.cli("install")
        eventually(lambda: self.s.run("display", "-pt", "%0", "#{@am_mark}") == "R")
        server = Server.connect(self.s.socket)
        with server.writer():
            frame.write_text(IDLE)
            eventually(lambda: self.s.run("capture-pane", "-pt", "%0").startswith(IDLE))
            first = scan.reconcile(server, "event", budget=0)
            self.assertEqual(first.deferred, 1)
            self.assertTrue(first.pending)
            last = scan.reconcile(server, "follow", budget=0)
            self.assertEqual(last.deferred, 0)
            self.assertTrue(last.pending)
