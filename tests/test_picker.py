import curses
import os
import time
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from unittest.mock import Mock, patch

from monitor import inventory, labels, navigate, picker, sidebar
from monitor.inventory import clients
from monitor.model import Event, Phase
from monitor.tmux import Server, TmuxError
from tests.support import TmuxTest, eventually


class MouseInputTest(unittest.TestCase):
    def setUp(self) -> None:
        self.panel = picker.Picker(Mock(), Mock(), "session")
        self.panel.colors = {}
        self.panel.next_read = time.monotonic() + 5
        self.win = Mock()
        self.win.getmaxyx.return_value = (4, 10)
        self.enterContext(patch.object(picker, "WHEEL_DOWN", 0))
        self.enterContext(patch.object(curses, "curs_set"))
        self.enterContext(patch.object(curses, "set_escdelay"))
        self.mask = self.enterContext(patch.object(curses, "mousemask"))
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def read(self) -> str | int | picker.Mouse | None:
        return self.panel.read_key(self.win)

    def test_native_wheel(self) -> None:
        self.win.get_wch.return_value = curses.KEY_MOUSE
        with patch.object(picker, "WHEEL_DOWN", 1 << 21), patch.object(curses, "mouseinterval"), \
                patch.object(curses, "getmouse", return_value=(0, 1, 3, 0, picker.WHEEL_DOWN)), picker.setup_screen():
            self.mask.assert_called_once_with(curses.BUTTON1_PRESSED | curses.BUTTON4_PRESSED | picker.WHEEL_DOWN)
            self.assertEqual(self.read(), picker.Mouse(3, 1))
        self.assertEqual(self.output.getvalue(), "")

    def test_legacy_mouse_cleanup(self) -> None:
        for error in (None, RuntimeError):
            self.output.seek(0)
            self.output.truncate()
            self.win.get_wch.side_effect = error or iter("q")
            if error:
                with self.assertRaises(error):
                    self.panel.loop(self.win)
            else:
                self.panel.loop(self.win)
            self.assertEqual(self.output.getvalue(), "\x1b[?1000h\x1b[?1006h\x1b[?1006l\x1b[?1000l")
            self.mask.assert_not_called()

    def test_sgr_press_and_ignored_reports(self) -> None:
        for report, expected in (("0;10;4M", picker.Mouse(3)), ("64;1;1M", picker.Mouse(0, -1)),
                                 ("65;9;4M", picker.Mouse(3, 1)), ("0;1;1m", None),
                                 ("0;11;1M", None), ("64;1;0M", None), ("0;1;5M", None),
                                 ("0;0;1M", None), (";1;1M", None), ("68;1;2M", None)):
            with self.subTest(report=report):
                self.win.get_wch.side_effect = iter("\x1b[<" + report + "q")
                self.win.timeout.reset_mock()
                self.assertEqual(self.read(), expected)
                self.assertEqual(self.win.timeout.call_args, self.win.timeout.call_args_list[0])
                self.assertEqual(self.read(), "q")

    def test_failed_probe_preserves_keys(self) -> None:
        for keys, expected in (("\x1bq", ["\x1b", "q"]), ("\x1b[q", ["\x1b", "[", "q"]),
                               (["\x1b", curses.error, "q"], ["\x1b", "q"]),
                               (["\x1b", "[", "<", curses.error, "q"], [None, "q"]),
                               ("\x1b[<0;2q", [None, "q"]), ("\x1b[<;\x1b[<0;1;1M", [None, picker.Mouse(0)])):
            with self.subTest(keys=keys):
                self.win.get_wch.side_effect = iter(keys)
                self.assertEqual([self.read() for _ in expected], expected)

    def test_overlong_report_does_not_swallow_later_typing(self) -> None:
        self.win.get_wch.side_effect = iter([*"\x1b[<", *("0" * 29), curses.error, "7", "m"])
        with patch.object(picker, "time") as clock:
            clock.monotonic.return_value = 1.0
            self.assertIsNone(self.read())
            clock.monotonic.return_value = 1.026
            self.assertEqual(self.read(), "7")
            self.assertEqual(self.read(), "m")

    @patch("monitor.picker.time.monotonic", return_value=1.0)
    def test_overlong_then_valid_report(self, clock: Mock) -> None:
        self.win.get_wch.side_effect = iter("\x1b[<" + "0" * 29 + ";1;1M\x1b[<65;2;2M")
        self.assertIsNone(self.read())
        clock.return_value = 1.030
        self.assertEqual(self.read(), picker.Mouse(1, 1))


class PickerTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        self.s.run("set", "-g", "@agent-monitor-side-mode", "popup", ";", "split-window", "-d", "sleep 600")
        self.s.run("resize-pane", "-Zt", "%0")
        self.s.run("new", "-ds", "two", "sleep 600")
        self.s.agent("codex", "tool\n\n\n\n\nPreview the following command", "%2")
        self.s.cli("install")
        self.s.enqueue(Event.REQUEST, "%2", wake=True)
        self.c = self.s.attach()
        self.server = Server.connect(self.s.socket)
        self.place_marker_under_panel("%0")
        eventually(lambda: self.s.run("display", "-pt", "%2", "#{@am_mark}") == "W")

    def place_marker_under_panel(self, pane: str) -> None:
        width = int(self.s.run("display", "-pt", pane, "#{pane_width}"))
        self.s.run("respawn-pane", "-kt", pane,
                   f"printf '\\033[8;{width - 26}Hvisible-pane'; exec sleep 600")
        self.c.read_until(b"visible-pane")

    def overlay(self) -> bool:
        return "@am_picker_" in self.s.run("show", "-s")

    def popup(self, chord: bytes, marker: bytes = b"Agents") -> bytes:
        self.c.send(chord)
        eventually(self.overlay)
        return self.c.read_until(marker)

    def wait_for_dismissal(self) -> None:
        self.c.read_until(b"visible-pane")
        self.assertFalse(self.overlay())
        self.assertEqual(clients(self.server)[0].pane, "%0")

    def toggle(self, chord: bytes) -> None:
        original = self.s.run("display", "-pt", "%0", "#{window_layout} #{window_zoomed_flag}")
        self.popup(chord)
        self.c.send(b"/code" + chord)
        self.wait_for_dismissal()
        self.assertEqual(self.s.run("display", "-pt", "%0", "#{window_layout} #{window_zoomed_flag}"), original)

    def test_occupied_side_key_keeps_wide_picker_and_user_binding(self) -> None:
        self.s.run("bind", "B", "set", "-g", "@user_side", "pressed")
        self.s.cli("install")
        self.c.send(b"\x02B")
        eventually(lambda: self.s.run("show", "-gqv", "@user_side") == "pressed")
        self.popup(b"\x02G")
        self.c.send(b"q")
        self.wait_for_dismissal()

    def test_panel_uses_client_right_edge_from_left_split(self) -> None:
        self.s.run("resize-pane", "-Zt", "%0", ";", "select-layout", "-t", "@0", "even-horizontal")
        self.place_marker_under_panel("%1")
        width = int(self.s.run("display", "-p", "#{client_width}"))
        self.assertLess(int(self.s.run("display", "-pt", "%0", "#{pane_width}")), width)
        screen = self.popup(b"\x02B")
        first_inner_column = width - 34 + 2
        self.assertIn(f"\x1b[2;{first_inner_column}H".encode(), screen)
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
        self.s.agent("codex", "fixture", "%0")
        # The top row is visible before the popup releases input. Row 7, column 91 is under both popups.
        self.s.agent("codex", "work" + "\n" * 6 + " " * 90 + "visible-work", "%1")
        self.s.enqueue(Event.PROMPT, "%1")
        self.s.cli("scan")

    def test_mouse_click_jumps_in_both_popups(self) -> None:
        self.s.run("set", "-g", "prefix", "C-j")
        self.prepare_mouse_list()
        for chord, x, y in ((b"\x0aB", 90, 5), (b"\x0aB", 90, 6), (b"\x0aG", 26, 7)):
            with self.subTest(chord=chord, y=y):
                self.popup(chord, b"RUN")
                self.c.send(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m".encode())
                eventually(lambda: not self.overlay())
                self.c.read_until(b"visible-work")
                self.assertEqual(clients(self.server)[0].pane, "%1")
                self.c.send(b"\x0aQ")
                eventually(lambda: clients(self.server)[0].pane == "%0")

    def test_popup_wheel_moves_selection_before_enter(self) -> None:
        self.prepare_mouse_list()
        self.popup(b"\x02G", b"RUN")
        self.c.send(b"\x1b[<65;26;7M\r")
        eventually(lambda: not self.overlay())
        self.assertEqual(clients(self.server)[0].pane, "%1")

    def test_popup_wheel_up_returns_to_waiting_agent(self) -> None:
        self.prepare_mouse_list()
        self.popup(b"\x02G", b"RUN")
        self.c.send(b"j\x1b[<64;26;7M\r")
        eventually(lambda: not self.overlay())
        self.assertEqual(clients(self.server)[0].pane, "%2")

    def test_mouse_targets_only_displayed_live_rows(self) -> None:
        self.s.agent("codex", "fixture", "%1")
        self.s.enqueue(Event.PROMPT, "%1")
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
        self.s.run("resize-pane", "-Zt", "%0", ";", "set", "-g", "@agent-monitor-side-mode", "session",
                   ";", "set", "-g", "@agent-monitor-side-start", "off")
        self.s.cli("install")
        self.s.enqueue(Event.REQUEST, "%2")
        self.prepare_mouse_list()
        self.c.send(b"\x02B")

        def view() -> str:
            return self.s.run("capture-pane", "-pt", "%3")

        eventually(lambda: self.s.run("display", "-p", "#{window_panes}") == "3")
        self.s.capture_until("%3", "Waiting for approval", "RUN")
        self.c.send(b"\x1b[<65;91;2M")
        eventually(lambda: "Waiting for approval" not in view())
        self.assertEqual(self.s.run("display", "-p", "#{pane_id}"), "%0")
        self.c.send(b"\x1b[<64;91;2M")
        self.s.capture_until("%3", "Waiting for approval")
        self.assertEqual(self.s.run("display", "-p", "#{pane_id}"), "%0")
        for y in (4, 5):
            self.c.send(f"\x1b[<0;91;{y}M\x1b[<0;91;{y}m".encode())
            eventually(lambda: self.s.run("display", "-p", "#{pane_id}") == "%1")
            self.assertIn("Agents", view())
            self.c.send(b"\x02Q")
            eventually(lambda: self.s.run("display", "-p", "#{pane_id}") == "%0")

    def test_attention_in_both_popups(self) -> None:
        for chord in (b"\x02B", b"\x02G"):
            screen = self.popup(chord, b"Waiting for approval")
            if chord == b"\x02G":
                self.assertIn(b"approval", screen.split(b"Waiting")[0])
            self.c.send(b"a")
            self.c.read_until(b"WAIT+DONE")
            self.c.send(b"q")
            self.wait_for_dismissal()

    def test_enter_revalidates_attention_without_selecting_a_replacement(self) -> None:
        self.s.agent("codex", "fixture", "%1")
        self.s.enqueue(Event.REQUEST, "%1")
        self.s.cli("scan")
        panel = picker.Picker(self.server, clients(self.server)[0], "side")
        panel.key("a")
        panel.refresh()
        pane = panel.selected.row.ref.pane
        self.s.enqueue(Event.TOOL, pane)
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
        self.s.agent("codex", "fixture")
        self.s.run("set", "-g", "@agent-monitor-side-mode", "session",
                   ";", "set", "-g", "@agent-monitor-side-start", "off")
        self.s.cli("install")
        self.s.enqueue(Event.REQUEST)
        self.s.enqueue(Event.REQUEST, "%2")
        self.s.cli("scan")
        server = Server.connect(self.s.socket)
        for row in inventory.rows(server):
            labels.save(server, row, "a界" * 15)
        self.c.send(b"\x02B")

        side = eventually(self.s.panel)
        rows = self.s.capture_until(side, "a界").splitlines()[1:5]
        for heading in rows[::2]:
            self.assertRegex(heading, r"^ WAIT +\d+s codex approval +\$[01]:0\.0$")
        self.assertNotEqual(rows[0][-6:], rows[2][-6:])
        for name in rows[1::2]:
            self.assertRegex(name, r"^   a界.*…$")
        for row in rows:
            self.assertLessEqual(sum(map(labels.cells, row)), 33)
        self.assertRegex(self.s.run("capture-pane", "-ept", side), r"38;5;203")
        self.s.run("select-pane", "-t", side)
        self.c.send(b"?")
        self.s.capture_until(side, "toggle WAIT + DONE")
        self.c.send(b"?a\t/a\r")
        self.s.capture_until(side, "WAIT+DONE", "W1", "a界")
        self.c.send(b"na")
        self.s.capture_until(side, "Name: a", "WAIT+DONE")
        self.c.send(b"\x1b")
        eventually(lambda: "Name:" not in self.s.run("capture-pane", "-pt", side))
        self.c.send(b"va")
        self.s.capture_until(side, "WAIT+DONE  Preview")
        self.c.send(b"q/zz\r")
        self.s.capture_until(side, "No matching WAIT or DONE")
        self.c.send(b"a")
        self.s.capture_until(side, "No matching agents")

    def test_agents_take_two_lines_only_when_narrow_and_all_fit(self) -> None:
        panel = picker.Picker(self.server, clients(self.server)[0], "session")
        row, = inventory.rows(self.server)
        rows = [row, replace(row, ref=replace(row.ref, pane="%1", index=1))]
        with patch.object(inventory, "rows", return_value=rows):
            panel.refresh()
        panel.colors = {}
        win = Mock()
        for size, lines in (((7, 34), 2), ((6, 34), 1), ((7, 54), 2), ((7, 55), 1)):
            with self.subTest(size=size):
                win.getmaxyx.return_value = size
                panel.draw(win)
                self.assertEqual(panel.targets, [item for item in panel.items for _ in range(lines)])
        item = next(item for item in panel.items if item.row == row)
        for width, heading in ((33, " WAIT  2m codex approval      0.0"), (22, " WAIT  2m codex    0.0"),
                               (15, " WAIT  2m   0.0"), (12, " WAIT    0.0")):
            self.assertEqual(item.card(width, row.state.since + 120, False)[0], heading)

    def test_dims_only_unselected_agents_idle_for_ten_minutes(self) -> None:
        panel = picker.Picker(self.server, clients(self.server)[0], "session")
        row, = inventory.rows(self.server)
        cases = ((Phase.IDLE, False, 600, curses.A_DIM), (Phase.IDLE, False, 599, 0), (Phase.IDLE, True, 600, 0),
                 (Phase.WORKING, False, 600, 0), (Phase.WAITING, False, 600, 0))
        win = Mock()
        win.getmaxyx.return_value = (15, 34)
        panel.colors = {}
        for phase, unread, seconds, style in cases:
            with self.subTest(phase=phase, unread=unread, seconds=seconds):
                state = replace(row.state, phase=phase, unread=unread, since=1000)
                item = picker.Item(replace(row, state=state), row.ref.aliases[0], "name")
                panel.items = [item]
                for panel.selected, expected in ((None, style), (item, curses.A_REVERSE)):
                    with patch("time.time", return_value=1000 + seconds):
                        panel.draw(win)
                    self.assertEqual(win.chgat.call_args.args[-1], expected)

    def test_reordering_done_and_monochrome_unknown_detail(self) -> None:
        panel = picker.Picker(self.server, clients(self.server)[0], "session")
        row, = inventory.rows(self.server)
        done = replace(row, ref=replace(row.ref, pane="%1", index=1),
                       state=replace(row.state, phase=Phase.IDLE, unread=True, since=100))
        unknown = replace(row, state=replace(row.state, phase=Phase.UNKNOWN, rule="unverified"))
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
            text = win.addstr.call_args_list[1].args[2]
            self.assertIn("DONE", text)
            self.assertIn("1h", text)
            self.assertEqual(win.chgat.call_args_list[0].args[-1], curses.A_REVERSE)
            panel.key("j")
            panel.draw(win)
            self.assertIn("Cannot verify process", win.addstr.call_args_list[-2].args[2])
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
                    return f"{current} @0 {identity}\n" + super().call(*inventory.CLIENTS)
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
        self.popup(b"\x02V", b"following command")
        self.c.send(b"\x1b")
        self.wait_for_dismissal()
        self.popup(b"\x02G")
        self.s.cli("disable")
        self.wait_for_dismissal()

    def test_side_popup_left_and_invalid_position_falls_back_to_right(self) -> None:
        self.s.run("set", "-g", "@agent-monitor-side-width", "50")
        right_edge = int(self.s.run("display", "-p", "#{client_width}")) - 34
        for position, first_column in (("left", 2), ("center", right_edge + 2)):
            self.s.run("set", "-g", "@agent-monitor-side-position", position)
            self.s.cli("install")
            self.assertEqual("invalid @agent-monitor-side-position" in self.s.cli("doctor"), position == "center")
            screen = self.popup(b"\x02B")
            self.assertIn(f"\x1b[2;{first_column}H".encode(), screen)
            self.c.send(b"q")
            eventually(lambda: not self.overlay())
            self.assertEqual(clients(self.server)[0].pane, "%0")
