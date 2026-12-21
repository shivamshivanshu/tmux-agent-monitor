from __future__ import annotations

import curses
import os
import time
from dataclasses import replace
from unittest.mock import Mock, patch

from monitor import inventory, labels, navigate, picker, sidebar
from monitor.inventory import clients
from monitor.model import Phase
from monitor.tmux import Server, TmuxError
from tests.support import IDLE, WAIT, WORK, TmuxTest, eventually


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

    def prepare_mouse_list(self) -> None:
        self.s.run("set", "-g", "mouse", "on")
        self.s.agent("codex", IDLE, "%0")
        self.s.agent("codex", WORK, "%1")
        self.s.cli("scan")

    def test_mouse_click_jumps_in_both_popups(self) -> None:
        self.s.run("set", "-g", "prefix", "C-j")
        self.prepare_mouse_list()
        for chord, x, y in ((b"\x0aB", 90, 4), (b"\x0aG", 26, 7)):
            with self.subTest(chord=chord):
                self.c.send(chord)
                eventually(self.overlay)
                self.assertIn(b"RUN", self.c.read(0.4))
                self.c.send(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m".encode())
                eventually(lambda: not self.overlay())
                eventually(lambda: b"Working" in self.c.read(0.1))
                self.assertEqual(clients(self.server)[0].pane, "%1")
                self.c.send(b"\x0aQ")
                eventually(lambda: clients(self.server)[0].pane == "%0")

    def test_popup_wheel_moves_selection_before_enter(self) -> None:
        self.prepare_mouse_list()
        self.c.send(b"\x02G")
        eventually(self.overlay)
        self.assertIn(b"RUN", self.c.read(0.4))
        self.c.send(b"\x1b[<65;26;7M\r")
        eventually(lambda: not self.overlay())
        self.assertEqual(clients(self.server)[0].pane, "%1")

    def test_mouse_targets_only_displayed_live_rows(self) -> None:
        self.s.agent("codex", WORK, "%1")
        self.s.cli("scan")
        panel = picker.Picker(self.server, clients(self.server)[0], "wide")
        panel.refresh()
        panel.move(1)
        win = Mock()
        win.getmaxyx.return_value = (4, 34)
        panel.colors = {}
        panel.draw(win)
        with patch.object(navigate, "jump") as jump:
            for y in (0, 2, 3):
                self.assertFalse(panel.key(picker.Mouse(y)))
            panel.edit = "filter"
            self.assertFalse(panel.key(picker.Mouse(1)))
            panel.edit = ""
            jump.assert_not_called()
            self.assertTrue(panel.key(picker.Mouse(1)))
            self.assertEqual(jump.call_args.args[2].ref.pane, "%1")
            jump.reset_mock()
            panel.draw(win)
            self.s.run("kill-pane", "-t", "%1")
            self.assertFalse(panel.key(picker.Mouse(1)))
            jump.assert_not_called()

    def test_sidebar_mouse_scroll_without_focus_and_jump(self) -> None:
        self.s.run("resize-pane", "-Zt", "%0", ";", "set", "-g", "@agent-monitor-side-mode", "session")
        self.s.cli("install")
        self.prepare_mouse_list()
        self.c.send(b"\x02B")

        def view() -> str:
            return self.s.run("capture-pane", "-pt", "%3")

        eventually(lambda: self.s.run("display", "-p", "#{window_panes}") == "3")
        eventually(lambda: "Waiting for approval" in view() and "RUN" in view())
        self.c.send(b"\x1b[<65;91;2M")
        eventually(lambda: "Waiting for approval" not in view())
        self.assertEqual(self.s.run("display", "-p", "#{pane_id}"), "%0")
        self.c.send(b"\x1b[<64;91;2M")
        eventually(lambda: "Waiting for approval" in view())
        self.assertEqual(self.s.run("display", "-p", "#{pane_id}"), "%0")
        self.c.send(b"\x1b[<0;91;3M\x1b[<0;91;3m")
        eventually(lambda: self.s.run("display", "-p", "#{pane_id}") == "%1")
        self.assertIn("Agents", view())
        self.c.send(b"\x02Q")
        eventually(lambda: self.s.run("display", "-p", "#{pane_id}") == "%0")

    def test_attention_in_both_popups(self) -> None:
        for chord in (b"\x02B", b"\x02G"):
            self.c.send(chord)
            eventually(self.overlay)
            screen = self.c.read(0.35)
            self.assertIn(b"Waiting for approval", screen)
            if chord == b"\x02G":
                self.assertIn(b"approval", screen.split(b"Waiting")[0])
            self.c.send(b"a")
            self.assertIn(b"WAIT+DONE", self.c.read(0.35))
            self.c.send(b"q")
            self.wait_for_dismissal()

    def test_enter_revalidates_attention_without_selecting_a_replacement(self) -> None:
        self.s.agent("codex", WAIT, "%1")
        self.s.cli("scan")
        panel = picker.Picker(self.server, clients(self.server)[0], "side")
        panel.key("a")
        panel.refresh()
        pane = panel.selected.row.ref.pane
        (self.s.home / pane).write_text(WORK)
        eventually(lambda: "Working" in self.s.run("capture-pane", "-pt", pane))
        self.s.cli("scan")
        self.assertEqual(self.s.run("display", "-pt", pane, "#{@am_mark}"), "R")
        self.assertFalse(navigate.jump(self.server, panel.client, panel.selected.row, attention_only=True))
        with patch.object(navigate, "jump", side_effect=AssertionError):
            self.assertFalse(panel.key("\n"))
        self.assertIsNone(panel.selected)
        self.assertEqual(len(panel.items), 1)
        self.assertFalse(panel.key("\n"))
        self.assertEqual(clients(self.server)[0].pane, "%0")
        panel.key("k")
        self.assertNotEqual(panel.selected.row.ref.pane, pane)
        self.assertTrue(panel.key("\n"))
        self.assertEqual(clients(self.server)[0].pane, panel.selected.row.ref.pane)

    def test_rendered_session_rows_and_edit_keys(self) -> None:
        self.s.run("resize-pane", "-Zt", "%0")
        self.s.agent("codex", WAIT)
        self.s.run("set", "-g", "@agent-monitor-side-mode", "session")
        self.s.cli("install")
        self.s.cli("scan")
        server = Server.connect(self.s.socket)
        for row in inventory.rows(server):
            labels.save(server, row, "a界" * 15)
        self.c.send(b"\x02B")

        def panel() -> str:
            return self.s.run("list-panes", "-f", "#{m:* panel *,#{pane_start_command}}", "-F", "#{pane_id}")

        eventually(panel)
        side = panel()

        def view() -> str:
            return self.s.run("capture-pane", "-pt", side)

        eventually(lambda: "a界" in view())
        rows = view().splitlines()[1:3]
        for sid in ("$0", "$1"):
            self.assertIn(f"{sid}:0.0 a界", "\n".join(rows))
        for row in rows:
            self.assertIn("WAIT", row)
            self.assertTrue(row.endswith("…"), row)
            self.assertLessEqual(sum(map(labels.cells, row)), 33)
        self.assertRegex(self.s.run("capture-pane", "-ept", side), r"38;5;203")
        self.s.run("select-pane", "-t", side)
        self.c.send(b"?")
        eventually(lambda: "toggle WAIT + DONE" in view())
        self.c.send(b"?a\t/a\r")
        eventually(lambda: "WAIT+DONE" in view() and "W1" in view() and "a界" in view())
        self.c.send(b"na")
        eventually(lambda: "Name: a" in view() and "WAIT+DONE" in view())
        self.c.send(b"\x1b")
        eventually(lambda: "Name:" not in view())
        self.c.send(b"va")
        eventually(lambda: "WAIT+DONE  Preview" in view())
        self.c.send(b"q/zz\r")
        eventually(lambda: "No matching WAIT or DONE" in view())
        self.c.send(b"a")
        eventually(lambda: "No matching agents" in view())

    def test_reordering_done_and_monochrome_unknown_detail(self) -> None:
        panel = picker.Picker(self.server, clients(self.server)[0], "session")
        row, = inventory.rows(self.server)
        done = replace(row, ref=replace(row.ref, pane="%1", index=1),
                       state=replace(row.state, phase=Phase.IDLE, unread=True, since=100))
        unknown = replace(row, state=replace(row.state, phase=Phase.UNKNOWN, rule="partial-prompt"))
        panel.key("a")
        with patch.object(inventory, "rows", return_value=[row, done]):
            panel.refresh()
        panel.key("j")
        self.assertEqual(panel.selected.status, "DONE")
        with patch.object(inventory, "rows", return_value=[unknown, done]):
            panel.refresh()
            self.assertEqual(panel.items, [panel.selected])
            panel.key("a")
            panel.refresh()
        win = Mock()
        win.getmaxyx.return_value = (15, 34)
        with patch("curses.has_colors", return_value=False), patch("time.time", return_value=3800):
            panel.draw(win)
            _, _, text, style = win.addstr.call_args_list[1].args
            self.assertIn("DONE", text)
            self.assertIn("1h", text)
            self.assertEqual(style, curses.A_REVERSE)
            panel.key("j")
            panel.draw(win)
            self.assertIn("Incomplete prompt", win.addstr.call_args_list[-2].args[2])
        state = replace(row.state, rule="untrusted")
        item = picker.Item(replace(row, state=state), row.ref.aliases[0], "name")
        self.assertEqual(item.detail, "Waiting for input")
        self.assertNotIn(state.rule, item.line(80, time.time(), False))

    def test_session_retries_then_honors_preview_deadline_and_stale_epoch(self) -> None:
        nonce = "a" * 24
        identity = sidebar.Launch("$0", self.server.epoch, nonce, "%0", str(os.getpid())).identity
        keys = "v??xx"
        responses = iter(["timeout", *(["1"] * len(keys)), "0"])

        class PanelServer(Server):
            def call(self, *args: str) -> str:
                if args == ("show", "-sqv", sidebar.option("$0")):
                    return identity
                if args[:3] == ("display", "-pt", "%0") and args[3].startswith(self.guard):
                    current = next(responses)
                    if current == "timeout":
                        raise TmuxError("timeout")
                    return f"{current} @0 {identity}"
                return super().call(*args)

        screen = Mock()
        screen.getmaxyx.return_value = (30, 34)
        screen.get_wch.side_effect = keys
        with patch.dict(os.environ, TMUX_PANE="%0"), patch.object(picker, "setup_screen"), \
                patch("curses.wrapper", lambda run: run(screen)), patch.object(picker, "time") as clock, \
                patch.object(picker, "preview", wraps=picker.preview) as preview:
            clock.monotonic.return_value = 1.0
            sidebar.run(PanelServer.connect(self.s.socket), "$0", nonce)
        self.assertEqual(screen.get_wch.call_count, len(keys))
        screen.timeout.assert_called_with(500)
        preview.assert_called_once()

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

    def test_side_popup_left_and_invalid_position_falls_back_to_right(self) -> None:
        self.s.run("set", "-g", "@agent-monitor-side-width", "50")
        right_edge = int(self.s.run("display", "-p", "#{client_width}")) - 34
        for position, first_column in (("left", 2), ("center", right_edge + 2)):
            self.s.run("set", "-g", "@agent-monitor-side-position", position)
            self.s.cli("install")
            self.assertEqual("invalid @agent-monitor-side-position" in self.s.cli("doctor"), position == "center")
            self.c.read()
            self.c.send(b"\x02B")
            eventually(self.overlay)
            screen = self.c.read(0.35)
            self.assertIn(f"\x1b[2;{first_column}H".encode(), screen)
            self.assertIn(b"Agents", screen)
            self.c.send(b"q")
            eventually(lambda: not self.overlay())
            self.assertEqual(clients(self.server)[0].pane, "%0")
