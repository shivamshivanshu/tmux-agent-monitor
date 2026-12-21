from __future__ import annotations

import time

from monitor.inventory import clients
from monitor.tmux import Server
from tests.support import WAIT, TmuxTest, eventually


class PickerTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        self.s.run("split-window", "-d", "sleep 600")
        self.s.run("resize-pane", "-Zt", "%0")
        self.s.run("new", "-ds", "two", "sleep 600")
        self.s.agent("codex", "tool\n\n\n\n\n" + WAIT, "%2")
        self.s.cli("install")
        self.c = self.s.attach()
        self.server = Server.connect(self.s.socket)
        self.place_marker_under_panel("%0")
        eventually(lambda: self.s.run("display", "-p", "#{@am_W}") == "1")

    def place_marker_under_panel(self, pane: str) -> None:
        width = int(self.s.run("display", "-pt", pane, "#{pane_width}"))
        self.s.run("respawn-pane", "-kt", pane,
                   f"printf '\\033[8;{width - 26}Hvisible-pane'; exec sleep 600")
        eventually(lambda: "visible-pane" in self.s.run("capture-pane", "-pt", pane))
        self.c.read()

    def overlay(self) -> bool:
        return "@am_picker_" in self.s.run("show", "-s")

    def wait_for_dismissal(self) -> None:
        screen = bytearray()

        def pane_redrawn() -> bool:
            screen.extend(self.c.read(0.04))
            return b"visible-pane" in screen

        eventually(pane_redrawn)
        self.assertFalse(self.overlay())
        self.assertEqual(clients(self.server)[0].pane, "%0")

    def toggle(self, chord: bytes) -> None:
        original = self.s.run("display", "-pt", "%0", "#{window_layout} #{window_zoomed_flag}")
        self.c.send(chord)
        eventually(self.overlay)
        self.assertIn(b"Agents", self.c.read(0.35))
        self.c.send(b"/code" + chord)
        self.wait_for_dismissal()
        self.assertEqual(self.s.run("display", "-pt", "%0", "#{window_layout} #{window_zoomed_flag}"), original)

    def test_panel_uses_client_right_edge_from_left_split(self) -> None:
        self.s.run("resize-pane", "-Zt", "%0", ";", "select-layout", "-t", "@0", "even-horizontal")
        self.place_marker_under_panel("%1")
        width = int(self.s.run("display", "-p", "#{client_width}"))
        self.assertLess(int(self.s.run("display", "-pt", "%0", "#{pane_width}")), width)
        self.c.send(b"\x02B")
        eventually(self.overlay)
        screen = self.c.read(0.35)
        first_inner_column = width - 34 + 2
        self.assertTrue(f"\x1b[2;{first_inner_column}H".encode() in screen)
        self.assertTrue(b"Agents" in screen)
        self.c.send(b"\x02B")
        self.wait_for_dismissal()

    def test_toggle_and_enter(self) -> None:
        self.toggle(b"\x02B")
        self.s.run("set", "-g", "prefix", "C-a", ";", "set", "-g", "@agent-monitor-key-side", "Y")
        self.s.cli("install")
        self.toggle(b"\x01Y")
        self.c.send(b"\x01Y")
        eventually(self.overlay)
        self.c.send(b"\r")
        eventually(lambda: clients(self.server)[0].pane == "%2")
        eventually(lambda: not self.overlay())

    def test_peek_cancel_and_disable(self) -> None:
        self.c.send(b"\x02V")
        eventually(self.overlay)
        self.assertTrue(b"following command" in self.c.read(0.4))
        self.c.send(b"\x1b")
        self.wait_for_dismissal()
        self.c.send(b"\x02G")
        eventually(self.overlay)
        self.s.cli("disable")
        time.sleep(0.7)
        self.assertFalse(self.overlay())
        self.assertEqual(clients(self.server)[0].pane, "%0")
