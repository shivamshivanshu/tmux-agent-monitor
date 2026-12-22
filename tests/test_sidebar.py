import base64
import time
from dataclasses import dataclass
from unittest.mock import patch

from monitor import inventory, sidebar
from monitor.model import Event
from monitor.tmux import Server, TmuxError
from tests.support import Terminal, TmuxTest, eventually


@dataclass(frozen=True)
class LostReply(Server):
    command: str = ""

    def publish(self, *commands: str) -> None:
        super().publish(*commands)
        if any(self.command in command for command in commands):
            raise TmuxError("lost reply")


class SidebarTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        self.s.run("set", "-g", "@agent-monitor-side-start", "off")
        self.s.cli("install")
        self.c = self.s.attach()
        self.server = Server.connect(self.s.socket)

    def sides(self) -> dict[str, str]:
        rows = self.s.run("list-panes", "-a", "-f", "#{m:* panel *,#{pane_start_command}}",
                          "-F", "#{window_id} #{pane_id}")
        pairs = [row.split() for row in rows.splitlines()]
        self.assertEqual(len(set(map(tuple, pairs))), len(dict(pairs)))
        return dict(pairs)

    def opened(self, window: str = "@0") -> str:
        pane = eventually(lambda: self.sides().get(window, ""))
        self.s.capture_until(pane, "Agents")
        return pane

    def toggle(self) -> str:
        self.c.send(b"\x02B")
        return self.opened()

    def hidden(self) -> None:
        eventually(lambda: not self.sides())

    def detach(self, client: Terminal, *args: str) -> None:
        self.s.run("detach", "-t", client.name, *args)
        client.read(1)

    def state(self, target: str, fmt: str = sidebar.GEOMETRY) -> str:
        return self.s.run("display", "-pt", target, fmt)

    def test_closed_sidebar_reads_one_options_snapshot(self) -> None:
        calls = []

        def record(server: Server, *args: str) -> str:
            calls.append(args)
            return call(server, *args)

        with self.server.writer():
            self.s.run("set", "-s", "@am_save_views", "1_2:$0:@0.%0 3_4:$0:@0.%1")
            call = Server.call
            with patch.object(Server, "call", record):
                sidebar.sync(self.server)
            self.assertEqual([args for args in calls if args[0] == "show"], [("show", "-s")])
            self.assertFalse(self.s.run("show", "-sqv", "@am_save_views"))

    def test_detached_sessions_skip_window_queries_but_resume_and_expire(self) -> None:
        self.detach(self.c, ";", "new", "-ds", "other", "sleep 600",
                    ";", "new", "-ds", "third", "sleep 600")
        self.start()
        self.server = Server.connect(self.s.socket)
        with self.server.writer():
            self.assertEqual(sidebar.entries(self.server), [("$0", "on"), ("$1", "on"), ("$2", "on")])
            with patch.object(Server, "call", autospec=True, side_effect=Server.call) as calls:
                sidebar.sync(self.server)
            self.assertNotIn("display", [call.args[1] for call in calls.call_args_list])
            self.s.run("kill-session", "-t", "third")
            sidebar.sync(self.server)
            self.assertEqual(sidebar.entries(self.server), [("$0", "on"), ("$1", "on")])
        client = self.s.attach("other")
        self.opened("@1")
        self.detach(client)
        self.hidden()
        self.s.attach("other")
        self.opened("@1")

    def test_follow_rapid_switch_preserves_process_focus_and_unequal_layout(self) -> None:
        self.s.run("split-window", "-h", "-l", "25", "sleep 600",
                   ";", "new-window", "-d", "sleep 600", ";", "new-window", "-d", "sleep 600")
        original = self.state("@0")
        side = self.toggle()
        pid = self.state(side, "#{pane_pid}")
        self.assertEqual(self.state("@0", "#{pane_id}"), "%1")
        self.assertEqual(self.state(side, "#{pane_width}"), "34")
        self.s.run("select-pane", "-t", "%0", ";", "select-window", "-t", "@1",
                   ";", "select-window", "-t", "@0", ";", "select-window", "-t", "@2")
        self.assertEqual(self.opened("@2"), side)
        self.assertEqual(self.state(side, "#{pane_pid}"), pid)
        self.assertEqual(self.state("@0"), original)
        self.assertEqual(self.state("@0", "#{pane_id}"), "%0")
        self.assertEqual(self.state("@2", "#{pane_id}"), "%3")
        self.s.run("select-window", "-t", "@0")
        self.assertEqual(self.opened(), side)
        self.s.run("resize-pane", "-t", "%1", "-x", "40")
        self.c.send(b"\x02B")
        self.hidden()
        self.assertNotEqual(self.state("@0"), original)

    def test_single_work_pane_stays_zoomed_until_unzoom_or_switch(self) -> None:
        self.s.run("new-window", "-d", "sleep 600")
        pane = self.toggle()
        zoom = "#{window_zoomed_flag}:#{pane_id}"
        self.s.run("resize-pane", "-Zt", "%0")
        for _ in range(2):
            self.s.cli("scan")
            self.assertEqual(self.state("@0", zoom), "1:%0")
            self.assertEqual(self.sides(), {"@0": pane})
        self.s.run("resize-pane", "-Zt", "%0")
        self.s.cli("scan")
        self.assertEqual(self.opened(), pane)
        with self.server.writer():
            self.s.run("resize-pane", "-Zt", "%0", ";", "select-window", "-t", "@1")
            sidebar.sync(self.server)
            self.assertEqual(self.state("@0", "#{window_panes}:#{pane_id}"), "1:%0")
            self.assertIn("@1", self.sides())
        self.opened("@1")
        self.s.run("resize-pane", "-Zt", "%1")
        self.s.cli("disable")
        self.hidden()
        self.assertEqual(self.state("@1", "#{window_panes}:#{pane_id}"), "1:%1")

    def test_window_resize_keeps_width_without_undoing_manual_edits(self) -> None:
        self.s.run("resize-window", "-x", "200")
        pane = self.toggle()
        for width in ("115", "160"):
            self.s.run("resize-window", "-x", width)
            self.s.cli("scan")
            self.assertEqual(self.state(pane, "#{pane_width}"), "34")
        owner = sidebar.Launch.parse("$0", self.s.run("show", "-sqv", sidebar.option("$0")))
        assert owner
        self.assertFalse(owner.layout)
        self.s.run("resize-pane", "-t", pane, "-x", "25")
        self.s.cli("scan")
        self.assertEqual(self.state(pane, "#{pane_width}"), "25")
        self.s.run("split-window", "-dt", pane, "sleep 600", ";", "resize-window", "-x", "190")
        with self.server.writer():
            before = self.state("@0")
            sidebar.sync(self.server)
            self.assertEqual(self.state("@0"), before)

    def test_zoom_switch_reload_disable_and_conflict(self) -> None:
        self.s.run("split-window", "-dh", "-l", "20", "sleep 600",
                   ";", "new-window", "-d", "sleep 600")
        self.toggle()
        with self.server.writer():
            self.s.run("resize-pane", "-Zt", "%1", ";", "select-window", "-t", "@1")
        self.opened("@1")
        zoom = "#{window_zoomed_flag}:#{pane_id}"
        self.assertEqual(self.state("@0", zoom), "1:%1")
        self.s.run("select-window", "-t", "@0")
        self.hidden()
        self.s.run("resize-pane", "-Zt", "%1")
        self.opened()
        self.s.cli("install")
        self.opened()
        self.s.run("resize-pane", "-Zt", "%0")
        self.s.cli("disable")
        self.hidden()
        self.assertEqual(self.state("@0", zoom), "1:%0")
        self.assertNotIn("@am_side", self.s.run("show", "-s"))
        self.s.run("bind", "B", "display", "mine")
        self.s.cli("install")
        self.assertIn("skipped key for side", self.s.cli("doctor"))

    def test_retired_style_cannot_disable_panel(self) -> None:
        self.s.run("set", "-g", "@agent-monitor-style", "off")
        self.start()
        self.opened()

    def test_narrow_link_detach_and_mode_change(self) -> None:
        self.toggle()
        self.s.run("resize-window", "-x", "114")
        self.hidden()
        self.s.run("resize-window", "-x", "115")
        self.opened()
        self.s.run("new", "-ds", "other", "sleep 600", ";", "link-window", "-s", "@0", "-t", "other:2")
        self.hidden()
        self.s.run("unlink-window", "-t", "other:2")
        self.opened()
        self.detach(self.c)
        self.hidden()
        self.s.attach()
        self.opened()
        self.s.run("set", "-g", "@agent-monitor-side-mode", "popup")
        self.s.cli("install")
        self.hidden()
        self.assertNotIn("@am_side", self.s.run("show", "-s"))

    def test_sync_isolation_before_recovery(self) -> None:
        self.s.run("respawn-pane", "-kt", "%0", "cat", ";", "split-window", "-d", "cat")
        side = self.toggle()
        with self.server.writer():
            self.s.run("set", "-w", "synchronize-panes", "on", ";", "set-buffer", "paste",
                       ";", "send-keys", "-t", "%0", "/", ";", "paste-buffer", "-t", "%0")
            self.assertEqual(self.state(side, "#{synchronize-panes}"), "0")
            eventually(lambda: "/paste" in self.s.run("capture-pane", "-pt", "%0"))
            self.s.run("select-pane", "-t", side, ";", "set-buffer", "back",
                       ";", "send-keys", "-t", side, "?", ";", "paste-buffer", "-t", side)
            time.sleep(0.3)
            for work in ("%0", "%1"):
                text = self.s.run("capture-pane", "-pt", work)
                self.assertNotIn("?", text)
                self.assertNotIn("back", text)
            self.assertNotIn("paste", self.s.run("capture-pane", "-pt", side))
        self.s.cli("scan")
        self.hidden()
        self.s.run("set", "-w", "synchronize-panes", "off", ";", "set", "-pt", "%1", "synchronize-panes", "on")
        self.s.cli("scan")
        self.hidden()
        self.s.run("set", "-put", "%1", "synchronize-panes")
        self.s.cli("scan")
        self.opened()

    def test_kill_and_replacement_turn_off(self) -> None:
        self.s.run("set", "-w", "remain-on-exit", "on")
        side = self.toggle()
        self.assertEqual(self.state(side, "#{remain-on-exit}"), "off")
        self.s.run("kill-pane", "-t", side)
        eventually(lambda: not sidebar.entries(self.server))
        replacement = self.toggle()
        self.s.run("respawn-pane", "-kt", replacement, "sleep 600")
        self.s.cli("scan")
        self.assertFalse(sidebar.entries(self.server))
        self.s.cli("disable")
        self.assertEqual(self.state(replacement, "#{pane_dead}"), "0")

    def test_return_to_respawned_work_pane_before_reconciliation(self) -> None:
        self.s.agent("codex", "fixture")
        self.s.enqueue(Event.REQUEST)
        self.s.cli("scan")
        pane = self.toggle()
        with self.server.writer():
            self.s.run("set", "-s", "@am_session_side", "0", ";", "select-pane", "-t", pane,
                       ";", "respawn-pane", "-kt", pane, "sleep 600")
        self.c.send(b"\x02A")
        eventually(lambda: self.state("@0", "#{pane_id}") == "%0")
        self.assertTrue(sidebar.entries(self.server))
        self.c.send(b"\x02Q")
        eventually(lambda: self.state("@0", "#{pane_id}") == pane)

    def test_last_work_pane_exits(self) -> None:
        self.s.run("new-window", "-d", "sleep 600")
        first = self.toggle()
        self.s.run("kill-pane", "-t", "%0")
        self.assertNotEqual(self.opened("@1"), first)
        self.assertEqual(self.s.run("list-windows", "-F", "#{window_id}"), "@1")
        self.s.run("kill-pane", "-t", "%1")
        eventually(lambda: self.c.proc.poll() is not None)

    def test_ambiguous_input_then_help_edit_and_close(self) -> None:
        side = self.toggle()
        other = self.s.attach()
        self.s.run("select-pane", "-t", side)
        self.c.send(b"/q\x1bq")
        time.sleep(0.4)
        self.assertEqual(self.opened(), side)
        self.detach(other)
        self.c.send(b"?q/abc")
        eventually(lambda: "/abc" in self.s.run("capture-pane", "-pt", side))
        self.c.send(b"\x1b")
        eventually(lambda: "/abc" not in self.s.run("capture-pane", "-pt", side))
        self.c.send(b"q")
        self.hidden()
        self.assertFalse(sidebar.entries(self.server))

    def test_enter_and_return_same_and_other_session(self) -> None:
        self.s.run("new-window", "-d", "sleep 600", ";", "new", "-ds", "other", "sleep 600")
        self.s.agent("codex", "fixture", "%1")
        self.s.agent("codex", "fixture", "%2")
        self.s.enqueue(Event.REQUEST, "%1")
        self.s.enqueue(Event.REQUEST, "%2")
        self.s.cli("scan")
        other = self.s.attach("other")
        other.send(b"\x02B")
        second = self.opened("@2")
        first = self.toggle()
        self.s.run("select-pane", "-t", first)
        self.c.send(b"\r")
        self.assertEqual(self.opened("@1"), first)
        self.assertEqual(self.state("@1", "#{pane_id}"), "%1")
        self.s.run("select-pane", "-t", first)
        self.c.send(b"j\r")
        eventually(lambda: {c.name: c.pane for c in inventory.clients(self.server)}
                   == {self.c.name: "%2", other.name: "%2"})
        eventually(lambda: self.sides() == {"@2": second})
        self.c.send(b"\x02Q")
        self.opened()
        self.assertEqual({c.name: c.pane for c in inventory.clients(self.server)},
                         {self.c.name: "%0", other.name: "%2"})
        self.assertEqual(self.opened("@2"), second)

    def test_lost_split_and_move_replies(self) -> None:
        self.s.run("new-window", "-d", "sleep 600")
        with self.server.writer():
            for command in ("split-window", "move-pane"):
                server = LostReply(**vars(self.server), command=command)
                if command == "split-window":
                    server.publish("set -s @am_side_0 on")
                else:
                    self.s.run("select-window", "-t", "@1")
                sidebar.sync(server)
                sidebar.sync(server)
                self.assertEqual(len(self.sides()), 1)
        self.opened("@1")
        self.s.cli("disable")
        self.hidden()

    def test_ui_starts_with_owner_registered_before_layout(self) -> None:
        with self.server.writer():
            name = sidebar.option("$0")
            self.server.publish(f"set -s {name} on")
            sidebar.sync(self.server)
            pane = self.sides()["@0"]
            value = self.s.run("show", "-sqv", name)
            self.s.run("set", "-s", name, ":".join(value.split(":")[:4]))
        self.assertEqual(self.opened(), pane)

    def test_partial_registration_and_failed_restore(self) -> None:
        self.s.run("split-window", "-dh", "sleep 600")
        pane = self.toggle()
        with self.server.writer():
            name = sidebar.option("$0")
            value = self.s.run("show", "-sqv", name)
            self.s.run("set", "-s", name, ":".join(value.split(":")[:2]),
                       ";", "new", "-ds", "other", "sleep 600", ";", "link-window", "-s", "@0", "-t", "other:2")
            sidebar.sync(self.server)
            self.assertNotIn(pane, self.sides().values())
            self.assertEqual(self.s.run("show", "-sqv", name), "on")
            self.s.run("unlink-window", "-t", "other:2")
            sidebar.sync(self.server)
            self.assertEqual(len(self.sides()), 1)
            launched = self.s.run("show", "-sqv", name)
            bad = base64.urlsafe_b64encode(b"invalid-layout").decode()
            self.s.run("set", "-s", name, launched.rsplit(":", 1)[0] + ":" + bad,
                       ";", "resize-pane", "-Zt", "%0")
            sidebar.cleanup(self.server, reload=False)
            self.assertEqual(self.state("@0", "#{window_zoomed_flag}:#{pane_id}"), "1:%0")
            self.assertFalse(self.sides())
            self.assertFalse(sidebar.entries(self.server))

    def test_stale_geometry_and_replacement_block_mutation(self) -> None:
        self.s.run("split-window", "-dh", "sleep 600")
        pane = self.toggle()
        with self.server.writer():
            value = sidebar.entries(self.server)[0][1]
            self.s.run("set", "-s", "@am_side_1", value)
            sidebar.sync(self.server)
            self.assertEqual(sidebar.entries(self.server), [("$0", value)])
            self.assertEqual(self.sides(), {"@0": pane})
            side = sidebar.Launch.parse("$0", value)
            assert side
            stale = sidebar.window(self.server, pane, side)
            assert stale
            self.s.run("resize-pane", "-t", "%0", "-x", "30")
            before = self.state("@0")
            sidebar.resize(self.server, stale, side, sidebar.Settings())
            self.assertEqual(self.state("@0"), before)
            self.assertEqual(sidebar.entries(self.server), [("$0", value)])
            sidebar.remove(self.server, "$0", stale, side, False)
            self.assertEqual(self.sides(), {"@0": pane})
            current = sidebar.window(self.server, pane, side)
            assert current
            self.s.run("respawn-pane", "-kt", pane, "sleep 600")
            sidebar.remove(self.server, "$0", current, side, False)
            sidebar.sync(self.server)
            self.assertEqual(self.state(pane, "#{pane_dead}"), "0")
            self.assertFalse(sidebar.entries(self.server))

    def start(self, policy: str = "on") -> None:
        self.s.run("set", "-g", "@agent-monitor-side-start", policy)
        self.s.cli("install")
        self.s.cli("scan")

    def test_configured_width_threshold_resize_and_defaults(self) -> None:
        self.s.run("set", "-g", "@agent-monitor-side-width", "20",
                   ";", "set", "-g", "@agent-monitor-min-work-width", "99",
                   ";", "resize-window", "-x", "119")
        self.start()
        self.assertEqual(self.s.run("show", "-sv", "@am_side_config"), "20:99:on:right")
        self.assertFalse(self.sides())
        self.assertEqual(sidebar.entries(self.server), [("$0", "on")])
        for width in ("120", "180"):
            self.s.run("resize-window", "-x", width)
            self.s.cli("scan")
            self.assertEqual(self.state(self.opened(), "#{pane_width}"), "20")
        self.s.run("set", "-g", "@agent-monitor-side-width", "120",
                   ";", "set", "-g", "@agent-monitor-min-work-width", "500")
        self.start("off")
        self.assertFalse(self.sides())
        self.s.run("resize-window", "-x", "621")
        self.assertEqual(self.state(self.opened(), "#{pane_width}"), "120")

    def test_invalid_options_warn_and_fall_back_individually(self) -> None:
        self.s.run("set", "-g", "@agent-monitor-side-width", "２０",
                   ";", "set", "-g", "@agent-monitor-min-work-width", "501")
        self.start("yes")
        warnings = self.s.cli("doctor")
        for name in ("side-width", "min-work-width", "side-start"):
            self.assertIn("invalid @agent-monitor-" + name, warnings)
        self.opened()
        self.s.run("set", "-g", "@agent-monitor-min-work-width", "20",
                   ";", "resize-window", "-x", "55")
        self.start()
        self.assertEqual(self.state(self.opened(), "#{pane_width}"), "34")

    def test_first_start_new_and_existing_session_and_manual_close(self) -> None:
        self.toggle()
        self.c.send(b"\x02B")
        self.hidden()
        self.s.run("new", "-ds", "other", "sleep 600")
        self.start()
        self.assertFalse(self.sides())
        self.assertEqual(sidebar.entries(self.server), [("$1", "on")])
        self.s.attach("other")
        self.s.run("kill-pane", "-t", self.opened("@1"))
        self.s.run("new", "-ds", "new", "sleep 600")
        self.s.cli("scan")
        self.assertEqual(sidebar.entries(self.server), [("$2", "on")])
        self.s.run("kill-session", "-t", "new")
        self.start("off")
        self.start()
        self.assertFalse(self.sides())
        self.assertFalse(sidebar.entries(self.server))
        self.s.cli("disable")
        self.assertNotIn("@am_side", self.s.run("show", "-s"))
        self.assertNotIn("@am_side", self.s.run("show", "-t", "first"))

    def test_start_deferred_by_zoom_and_q_survives_reload(self) -> None:
        self.s.run("split-window", "-h", "sleep 600", ";", "resize-pane", "-Z")
        self.start()
        self.assertFalse(self.sides())
        self.s.run("resize-pane", "-Z")
        self.opened()
        self.start("off")
        side = self.opened()
        self.s.run("select-pane", "-t", side)
        self.c.send(b"q")
        self.hidden()
        self.start()
        self.start()
        self.assertFalse(self.sides())
        self.s.run("set", "-g", "@agent-monitor-side-mode", "popup")
        self.start()
        self.assertFalse(self.sides())
        self.assertNotIn("@am_side", self.s.run("show"))

    def test_left_panel_follows_focus_restores_layout_and_resizes_on_left(self) -> None:
        self.s.run("set", "-g", "@agent-monitor-side-position", "left",
                   ";", "set", "-g", "@agent-monitor-side-width", "27",
                   ";", "split-window", "-h", "-l", "25", "sleep 600",
                   ";", "new-window", "-d", "sleep 600")
        original = self.state("@0")
        self.start()
        side = self.opened()
        geometry = "#{pane_left}:#{pane_width}"
        self.assertEqual(self.state(side, geometry), "0:27")
        self.assertEqual(self.state("@0", "#{pane_id}"), "%1")
        launch = sidebar.Launch.parse("$0", self.s.run("show", "-sqv", sidebar.option("$0")))
        assert launch
        self.assertEqual(self.state(side, launch.marker), "1")
        self.s.run("select-window", "-t", "@1")
        self.assertEqual(self.opened("@1"), side)
        self.assertEqual(self.state("@0"), original)
        self.assertEqual(self.state("@0", "#{pane_id}"), "%1")
        self.assertEqual(self.state("@1", "#{pane_id}"), "%2")
        self.assertEqual(self.state(side, geometry), "0:27")
        self.assertEqual(self.state(side, launch.marker), "1")
        self.s.run("resize-window", "-x", "160")
        self.s.cli("scan")
        self.assertEqual(self.state(side, geometry), "0:27")
        self.s.run("resize-window", "-x", "107")
        self.hidden()
        self.s.run("resize-window", "-x", "108")
        self.assertEqual(self.state(self.opened("@1"), geometry), "0:27")

    def test_position_reload_and_invalid_fallback_preserve_work_focus(self) -> None:
        self.s.run("split-window", "-h", "-l", "25", "sleep 600")
        original = self.state("@0")
        pane = self.toggle()
        right_edge = int(self.state("@0", "#{window_width}")) - 34
        for position, left in (("left", 0), ("right", right_edge), ("left", 0), ("top", right_edge)):
            self.s.run("set", "-g", "@agent-monitor-side-position", position)
            self.start("off")
            previous, pane = pane, self.opened()
            self.assertNotEqual(pane, previous)
            self.assertEqual(self.state(pane, "#{pane_left}"), str(left))
            self.assertEqual(self.state("@0", "#{pane_id}"), "%1")
            self.assertEqual("invalid @agent-monitor-side-position" in self.s.cli("doctor"), position == "top")
        self.c.send(b"\x02B")
        self.hidden()
        self.assertEqual(self.state("@0"), original)
