from __future__ import annotations

import json
import sys

from monitor.inventory import clients, read
from monitor.tmux import Server, TmuxError, bounded_read
from tests.support import IDLE, TmuxTest


class InventoryTest(TmuxTest):
    def test_linked_and_hostile_title(self) -> None:
        self.s.run("new-session", "-ds", "other", "sleep 600")
        self.s.run("link-window", "-s", "@0", "-t", "other:8")
        self.s.agent("codex", IDLE)
        self.s.cli("install")
        self.s.run("select-pane", "-t", "%0", "-T", "##(literal) esc to interrupt " + "x" * 4500)
        server = Server.connect(self.s.socket)
        refs = read(server)
        self.assertEqual(len(refs), 2)
        self.assertEqual([a.index for a in refs[0].aliases], [0, 8])
        explanation = self.s.cli("explain", "%0", "--json")
        self.assertNotIn("literal", explanation)
        self.assertEqual(json.loads(explanation)["observation"]["phase"], "idle")
        terminal = self.s.attach()
        self.assertEqual(clients(server)[0].name, terminal.name)
        self.assertEqual(clients(server)[0].target, "$0:@0.%0")

    def test_read_limits(self) -> None:
        for code in ("print('x'*90000)", "import time; time.sleep(10)"):
            with self.assertRaises(TmuxError):
                bounded_read([sys.executable, "-c", code], 65536)
