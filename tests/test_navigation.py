import subprocess
from argparse import Namespace
from unittest.mock import patch

from monitor import inventory, navigate
from monitor.inventory import clients
from monitor.model import Event
from monitor.tmux import Server
from tests.support import CLI, Scratch, TmuxTest, eventually


class NavigationTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        self.s.run("new", "-ds", "two", "sleep 600")
        self.s.run("new", "-ds", "three", "sleep 600")
        self.s.agent("codex", "fixture", "%1")
        self.s.agent("claude", "fixture", "%2")
        self.s.cli("install")
        self.s.enqueue(Event.REQUEST, "%1")
        self.s.enqueue(Event.NOTIFY, "%2", wake=True)
        eventually(lambda: self.s.run("list-panes", "-a", "-F", "#{@am_mark}", "-f", "#{@am_mark}") == "W\nW")
        self.client = self.s.attach()
        self.server = Server.connect(self.s.socket)

    def test_chain_return_two_clients_and_origin_replacement(self) -> None:
        other = self.s.attach("three")
        for key, pane in [(b"A", "%1"), (b"J", "%2"), (b"K", "%1"), (b"Q", "%0"), (b"A", "%1")]:
            self.client.send(b"\x02" + key)
            eventually(lambda: {c.name: c.pane for c in clients(self.server)}
                       == {self.client.name: pane, other.name: "%2"})
        self.s.run("respawn-pane", "-kt", "%0", "sleep 600")
        self.client.send(b"\x02Q")
        eventually(lambda: "@am_origin_" not in self.s.run("show", "-s"))
        self.assertEqual({c.name: c.pane for c in clients(self.server)}[self.client.name], "%1")

    def test_attention_rechecks_state_before_switching(self) -> None:
        client, = clients(self.server)
        target = "%1"
        waiting = [row for row in inventory.rows(self.server) if row.ref.pane == target]
        self.assertEqual(waiting[0].state.mark, "W")
        self.s.enqueue(Event.TOOL, target)
        self.s.cli("scan")
        self.assertEqual(self.s.run("display", "-pt", target, "#{@am_mark}"), "R")
        args = Namespace(command="jump", action="attention", client=client.name, source=None)
        origin = "@am_origin_" + client.key
        for saved in ("", "existing"):
            if saved:
                self.s.run("set", "-s", origin, saved)
            with patch.object(inventory, "rows", return_value=waiting):
                navigate.interactive(self.server, args)
            self.assertEqual(clients(self.server)[0].target, client.target)
            self.assertEqual(self.s.run("show", "-sqv", origin), saved)

    def test_cross_server_and_ambiguous_invocation(self) -> None:
        other = Scratch()
        self.addCleanup(other.close)
        other.start()
        pid = other.run("display", "-p", "#{pid}")
        for path, server_pid in [(other.socket, pid), (self.server.socket, self.server.pid)]:
            if path == self.server.socket:
                self.s.attach()
            result = subprocess.run([str(CLI), "-S", self.s.socket, "jump", "attention"],
                                    env=dict(self.s.env, TMUX=f"{path},{server_pid},0", TMUX_PANE="%0"),
                                    capture_output=True, timeout=3)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(all(c.pane == "%0" for c in clients(self.server)))
