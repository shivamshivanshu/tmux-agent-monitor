import json
import os
import signal

from monitor import inventory, process
from monitor.model import Identity
from monitor.scan import reconcile
from monitor.tmux import Server
from tests.support import CLAUDE, IDLE, WAIT, WORK, TmuxTest, eventually


class ScanTest(TmuxTest):
    def test_splits_confirm_unread_move_exit_and_repair(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.s.agent("claude", CLAUDE)
        frame = self.s.agent("codex", WORK, "%1")
        self.s.cli("install")

        def marks() -> str:
            return self.s.run("display", "-p", "#{P:#{@am_mark}}")

        eventually(lambda: marks() == "WR")
        self.s.run("set", "-pt", "%1", "@am_record", "v1_broken\tbad\nrecord")
        self.s.cli("scan")
        self.assertEqual(marks(), "WR")
        self.assertEqual(len(json.loads(self.s.cli("list", "--json"))["agents"]), 2)
        frame.write_text(IDLE)
        eventually(lambda: marks() == "WD", 5)
        listing = json.loads(self.s.cli("list", "--json"))
        self.assertTrue(listing["agents"][1]["unread"])
        self.assertEqual(self.s.cli("list").splitlines(), ["$0:@0.%0 claude waiting", "$0:@0.%1 codex done"])
        self.assertNotIn("Ask anything", self.s.cli("explain", "%1", "--json"))
        self.s.run("break-pane", "-ds", "%0")
        self.assertEqual(self.s.run("display", "-pt", "%0", "#{P:#{@am_mark}}"), "W")
        self.s.run("respawn-pane", "-kt", "%1", "sleep 600")
        self.s.cli("scan")
        self.assertEqual(self.s.run("display", "-pt", "%1", "#{@am_mark}"), "")
        self.assertEqual(self.s.run("display", "-pt", "%0", "#{@am_mark}"), "W")

    def test_auto_detect_after_first_tick_and_follow(self) -> None:
        self.s.cli("install")
        self.s.wait_for_bootstrap()
        frame = self.s.agent("codex", WAIT)

        def mark() -> str:
            return self.s.run("display", "-p", "#{@am_mark}")

        eventually(lambda: mark() == "W")
        frame.write_text(IDLE)
        eventually(lambda: mark() == "D", 5)
        self.s.attach()
        eventually(lambda: mark() == "")

    def test_cursor(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        with server.writer():
            self.assertEqual(reconcile(server, "manual", budget=0).deferred, 1)
            first = self.s.run("show", "-sv", "@am_cursor")
            self.assertTrue(first)
            self.assertEqual(reconcile(server, "follow", budget=0).deferred, 0)
            self.assertFalse(self.s.run("show", "-sqv", "@am_cursor"))

    def test_stopped_agent_reports_process_evidence(self) -> None:
        self.s.agent("codex", WORK)
        self.s.run("respawn-pane", "-kt", "%0", '"$HOME/codex" "$HOME/%0"; :')
        self.s.cli("install")
        eventually(lambda: self.s.run("display", "-p", "#{@am_mark}") == "R")
        refs = inventory.read(Server.connect(self.s.socket))
        owner = process.identify(refs[0], process.snapshot(refs))
        self.assertIsInstance(owner, Identity)
        self.assertNotEqual(owner.pid, refs[0].root)
        os.kill(owner.pid, signal.SIGSTOP)
        try:
            self.s.cli("scan")
            explanation = json.loads(self.s.cli("explain", "%0", "--json"))
            self.assertEqual(explanation["observation"],
                             {"phase": "suspended", "rule": "stopped", "source": "process"})
            self.assertEqual(explanation["previous"], "suspended")
        finally:
            os.kill(owner.pid, signal.SIGCONT)
        self.s.cli("scan")
        self.assertEqual(self.s.run("display", "-p", "#{@am_mark}"), "R")
