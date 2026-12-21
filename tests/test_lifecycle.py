from __future__ import annotations

import subprocess
import time

from monitor.tmux import TmuxError, Server
from tests.support import CLI, ROOT, TmuxTest, WORK, eventually


class LifecycleTest(TmuxTest):
    def test_repeated_install_cleanup_and_user_edits(self) -> None:
        self.s.run("bind", "G", "display", "mine", ";", "set-hook", "-g",
                   "session-created[7941]", "display mine")
        before = self.s.run("show", "-gv", "status-right")
        for _ in range(3):
            self.s.cli("install")
        self.assertIn("skipped key for picker", self.s.cli("doctor"))
        self.assertIn("mine", self.s.run("list-keys", "-T", "prefix"))
        self.assertEqual(self.s.run("show", "-gv", "status-right").count("@am_W"), 2)
        self.s.run("bind", "B", "display", "changed")
        self.s.run("set", "-gw", "window-status-format", "manual")
        self.s.cli("disable")
        self.s.cli("disable")
        self.assertEqual(before, self.s.run("show", "-gv", "status-right"))
        self.assertIn("changed", self.s.run("list-keys", "-T", "prefix"))
        self.assertIn("mine", self.s.run("show-hooks", "-g"))
        self.assertEqual("manual", self.s.run("show", "-gwv", "window-status-format"))
        for cmd in (("show", "-s"), ("show", "-p"), ("show",), ("show-hooks", "-g"),
                    ("show-hooks", "-gw"), ("list-keys",)):
            self.assertNotIn("@am_", self.s.run(*cmd))

    def test_disable_on_empty_persistent_server(self) -> None:
        self.s.run("set", "-s", "exit-empty", "off", ";", "set", "-g", "@agent-monitor-side-mode", "session")
        self.s.cli("install")
        eventually(lambda: self.s.run("show", "-sqv", "@am_last_scan"))
        self.s.run("kill-session")
        self.s.cli("disable")
        self.assertNotIn("@am_", self.s.run("show", "-s"))
        self.assertNotIn("am-", self.s.run("show-hooks", "-g"))

    def test_epoch_and_two_sockets(self) -> None:
        self.s.agent("codex", WORK)
        self.s.run("run-shell", str(ROOT / "agent-monitor.tmux"))
        old = Server.connect(self.s.socket)
        self.s.cli("install")
        old.publish("set -s @am_old_epoch 1")
        with self.assertRaises(TmuxError), old.writer():
            self.fail()
        self.assertEqual(self.s.run("show", "-sqv", "@am_old_epoch"), "")
        bad = subprocess.run([str(CLI), "list"], env=dict(self.s.env, TMUX=self.s.socket + ",1,0"),
                             capture_output=True, timeout=3)
        self.assertNotEqual(bad.returncode, 0)
        eventually(lambda: self.s.run("display", "-p", "#{@am_mark}") == "R")

    def test_poll_chain_and_old_tickets(self) -> None:
        self.s.cli("install")
        backend = self.s.run("show", "-sv", "@am_backend")
        ticket = self.s.run("show", "-sv", "@am_periodic")
        if backend == "poll":
            eventually(lambda: self.s.run("show", "-sv", "@am_periodic") != ticket)
        else:
            self.s.cli("scan", "periodic", ticket)
        new = self.s.run("show", "-sv", "@am_periodic")
        self.s.cli("scan", "periodic", ticket)
        self.assertNotEqual(ticket, new)
        self.assertEqual(self.s.run("show", "-sv", "@am_periodic"), new)

    def test_stale_timer_and_lost_follow(self) -> None:
        from monitor.schedule import arm
        self.s.cli("install")
        old = Server.connect(self.s.socket)
        self.s.cli("install")
        eventually(lambda: self.s.run("show", "-sqv", "@am_last_scan"))
        current = self.s.run("show", "-sv", "@am_periodic")
        arm(old, "periodic", 99)
        self.assertEqual(current, self.s.run("show", "-sv", "@am_periodic"))
        self.s.run("set", "-s", "@am_periodic", "0_lost", ";",
                   "set", "-s", "@am_follow", "0_lost")
        self.s.cli("scan", "event")
        recovered = self.s.run("show", "-sv", "@am_periodic")
        self.assertNotEqual(recovered, "0_lost")
        self.assertNotEqual(self.s.run("show", "-sqv", "@am_follow"), "0_lost")
        self.s.cli("scan", "event")
        self.assertEqual(recovered, self.s.run("show", "-sv", "@am_periodic"))

    def test_interrupted_cleanup(self) -> None:
        base = self.s.run("show", "-gv", "status-right")
        self.s.cli("install")
        self.s.run("set", "-su", "@am_epoch", ";", "set", "-pt", "%0", "@am_record", "bad\tfield")
        self.s.cli("disable")
        self.assertEqual(self.s.run("show", "-gv", "status-right"), base)
        self.assertNotIn("@am_", self.s.run("show", "-p"))
