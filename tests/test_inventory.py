import json
import sys

from monitor.inventory import clients, read, rows, scan_inputs
from monitor.schedule import cleanup_clients
from monitor.tmux import Server, TmuxError, bounded_read
from tests.support import TmuxTest


class InventoryTest(TmuxTest):
    def test_queries_do_not_look_like_another_server_to_continuum(self) -> None:
        self.assertFalse(Server.connect(self.s.socket).cmd[0].startswith("tmux"))

    def test_scan_snapshot_and_inbox_recheck(self) -> None:
        self.s.run("set", "-s", "@am_cursor", "%1,%0",
                   ";", "set", "-pt", "%0", "@am_record", "x\nscan injected")
        server = Server.connect(self.s.socket)
        self.assertEqual(scan_inputs(server), (read(server), "%1,%0:0", []))
        self.s.attach()
        self.s.attach()
        self.assertEqual(scan_inputs(server), (read(server), "%1,%0:0", clients(server)))
        self.s.run("set", "-pt", "%0", "@am_inbox", "new")
        current, = read(server)
        fresh, = read(server, verify=True)
        self.assertEqual((fresh.inbox, fresh.root, fresh.tty), ("new", current.root, current.tty))

    def test_linked_and_hostile_title(self) -> None:
        self.s.run("new-session", "-ds", "other", "sleep 600")
        self.s.run("link-window", "-s", "@0", "-t", "other:8")
        self.s.agent("codex", "fixture")
        self.s.cli("install")
        self.s.run("select-pane", "-t", "%0", "-T", "##(literal) esc to interrupt " + "x" * 4500)
        server = Server.connect(self.s.socket)
        refs = read(server)
        self.assertEqual(len(refs), 2)
        self.assertEqual([a.index for a in refs[0].aliases], [0, 8])
        self.s.cli("scan")
        self.assertEqual([row.ref.pane for row in rows(server)], ["%0"])
        explanation = self.s.cli("explain", "%0", "--json")
        self.assertNotIn("literal", explanation)
        self.assertEqual(json.loads(explanation)["observation"]["phase"], "idle")
        terminal = self.s.attach()
        self.assertEqual(clients(server)[0].name, terminal.name)
        self.assertEqual(clients(server)[0].target, "$0:@0.%0")

    def test_cleanup_keeps_only_attached_clients(self) -> None:
        server = Server.connect(self.s.socket)
        self.s.attach()
        active, = clients(server)
        for name in ("@am_origin_", "@am_picker_"):
            self.s.run("set", "-s", name + active.key, "1", ";", "set", "-s", name + "0_0", "1")
        cleanup_clients(server)
        for name in ("@am_origin_", "@am_picker_"):
            self.assertEqual(self.s.run("show", "-sqv", name + active.key), "1")
            self.assertFalse(self.s.run("show", "-sqv", name + "0_0"))

    def test_read_limits(self) -> None:
        for code in ("print('x'*90000)", "import time; time.sleep(10)"):
            with self.assertRaises(TmuxError):
                bounded_read([sys.executable, "-c", code], 65536)
