import json
import os
import signal
from dataclasses import replace
from unittest.mock import patch

from monitor import codec, inventory, process
from monitor.model import Event, Identity, Phase, Unknown
from monitor.scan import reconcile
from monitor.tmux import Server
from tests.support import TmuxTest, eventually


class ScanTest(TmuxTest):
    def test_focus_lookup_only_for_completion_or_unread(self) -> None:
        self.s.run("split-window", "-d", "sleep 600", ";", "set", "-s", "@am_epoch", "a" * 24)
        panes = ("%0", "%1")
        for pane in panes:
            self.s.agent("codex", "fixture", pane)
        server = Server.connect(self.s.socket)
        with server.writer(), patch("monitor.scan.visible", return_value=set()) as visible:
            for pane in panes:
                self.s.enqueue(Event.TOOL, pane)
            reconcile(server, "event")
            visible.assert_not_called()
            for pane in panes:
                self.s.enqueue(Event.STOP, pane)
            reconcile(server, "event")
            visible.assert_called_once()
            visible.reset_mock()
            visible.return_value = set(panes)
            reconcile(server, "event")
            visible.assert_called_once()
            self.assertFalse(any(row.state.unread for row in inventory.rows(server)))

    def test_splits_confirm_unread_move_exit_and_repair(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.s.agent("claude", "fixture")
        self.s.agent("codex", "private", "%1")
        self.s.cli("install")

        def marks() -> str:
            return self.s.run("display", "-p", "#{P:#{@am_mark}}")

        self.s.enqueue(Event.NOTIFY)
        self.s.enqueue(Event.PROMPT, "%1")
        self.s.cli("scan")
        self.assertEqual(marks(), "WR")
        self.s.run("set", "-pt", "%1", "@am_record", "v1_broken\tbad\nrecord")
        self.s.cli("scan")
        self.assertEqual(marks(), "W")
        self.assertEqual(len(json.loads(self.s.cli("list", "--json"))["agents"]), 2)
        self.s.enqueue(Event.STOP, "%1")
        self.s.cli("scan")
        self.assertEqual(marks(), "WD")
        listing = json.loads(self.s.cli("list", "--json"))
        self.assertTrue(listing["agents"][1]["unread"])
        self.assertEqual(self.s.cli("list").splitlines(), ["$0:@0.%0 claude waiting", "$0:@0.%1 codex done"])
        self.assertNotIn("private", self.s.cli("explain", "%1", "--json"))
        self.s.run("break-pane", "-ds", "%0")
        self.assertEqual(self.s.run("display", "-pt", "%0", "#{P:#{@am_mark}}"), "W")
        self.s.run("respawn-pane", "-kt", "%1", "sleep 600")
        self.s.cli("scan")
        self.assertEqual(self.s.run("display", "-pt", "%1", "#{@am_mark}"), "")
        self.assertEqual(self.s.run("display", "-pt", "%0", "#{@am_mark}"), "W")

    def test_auto_detect_after_first_tick_and_ack(self) -> None:
        self.s.cli("install")
        self.s.wait_for_bootstrap()
        self.s.agent("codex", "agent")
        server = Server.connect(self.s.socket)
        eventually(lambda: inventory.rows(server))
        self.s.enqueue(Event.STOP)
        self.s.cli("scan")
        self.assertEqual(inventory.rows(server)[0].state.mark, "D")
        self.s.attach()
        eventually(lambda: not inventory.rows(server)[0].state.mark)

    def test_output_and_resize_do_not_drive_state_or_capture(self) -> None:
        frame = self.s.agent("codex", "agent")
        self.s.run("set", "-s", "@am_epoch", "a" * 24)
        server = Server.connect(self.s.socket)
        with server.writer(), patch.object(Server, "preview", side_effect=AssertionError):
            reconcile(server, "bootstrap")
            original, = inventory.rows(server)
            self.assertEqual(original.state.rule, "no-hook")
            for text in ("• Working (1s • esc to interrupt)", "› Ask anything", "Would you like to proceed?"):
                frame.write_text(text)
                self.s.capture_until("%0", text)
                self.s.run("resize-window", "-x", "100", ";", "set", "-p", "@am_mark", "W",
                           ";", "set", "-p", "@am_ignore", "1", ";", "set", "-p", "@am_label", "stale")
                reconcile(server, "event")
                current, = inventory.rows(server)
                self.assertEqual(current.state, original.state)
                self.assertFalse(current.ref.mark or current.ref.ignored or current.ref.label)

    def test_unverified_preserves_pending_and_published_wait(self) -> None:
        self.s.agent("codex", "agent")
        self.s.run("set", "-s", "@am_epoch", "a" * 24)
        server = Server.connect(self.s.socket)
        with server.writer():
            reconcile(server, "manual")
            pending = codec.decode_hint(self.s.enqueue(Event.REQUEST))
            token = codec.encode_hint(replace(pending, acknowledged=True))
            with patch.object(process, "identify", return_value=Unknown("unavailable")):
                for _ in range(2):
                    self.assertEqual(reconcile(server, "event").stale, 0)
                    row, = inventory.rows(server)
                    self.assertEqual((row.state.phase, row.ref.inbox), (Phase.UNKNOWN, token))
            reconcile(server, "event")
            waiting, = inventory.rows(server)
            self.assertEqual(waiting.state.mark, "W")
            self.assertFalse(waiting.ref.inbox)
            with patch.object(process, "identify", return_value=Unknown("unavailable")):
                reconcile(server, "event")
            reconcile(server, "event")
            self.assertEqual(inventory.rows(server)[0].state, waiting.state)
            self.s.enqueue(Event.TOOL)
            self.s.agent("codex", "replacement")
            reconcile(server, "event")
            replacement, = inventory.rows(server)
            self.assertFalse(replacement.ref.inbox)
            self.assertEqual(replacement.state.rule, "no-hook")

    def test_focus_acknowledges_only_retained_stop_across_recovery(self) -> None:
        self.s.agent("codex", "agent")
        self.s.run("set", "-s", "@am_epoch", "a" * 24)
        server = Server.connect(self.s.socket)
        refs = inventory.read(server)
        owner = process.identify(refs[0], process.snapshot(refs))
        self.assertIsInstance(owner, Identity)
        with server.writer():
            for index, blocked in enumerate((Unknown("unavailable"), replace(owner, stopped=True))):
                with self.subTest(blocked=blocked):
                    self.s.attach()
                    turn = f"observed-{index}"
                    if index:
                        self.s.enqueue(Event.PROMPT, turn=turn)
                        reconcile(server, "event")
                    pending = codec.decode_hint(self.s.enqueue(Event.STOP, turn=turn))
                    with patch.object(process, "identify", return_value=blocked):
                        reconcile(server, "event")
                        self.s.close_clients()
                        reconcile(server, "event")
                        held = inventory.read_pane(server, "%0")
                        self.assertEqual(codec.decode_hint(held.inbox), replace(pending, acknowledged=True))
                    reconcile(server, "event")
                    row, = inventory.rows(server)
                    self.assertFalse(row.ref.inbox or row.state.unread)
                    self.assertEqual(row.state.revision, pending.revision)
                    self.s.enqueue(Event.PROMPT, turn=f"next-{index}")
                    self.s.enqueue(Event.STOP, turn=f"next-{index}")
                    reconcile(server, "event")
                    self.assertEqual(inventory.rows(server)[0].state.mark, "D")

    def test_blocked_inbox_cannot_starve_cursor(self) -> None:
        self.s.run("split-window", "-d", "sleep 600", ";", "set", "-s", "@am_epoch", "a" * 24)
        self.s.agent("codex", "agent")
        server = Server.connect(self.s.socket)
        with server.writer():
            pending = codec.decode_hint(self.s.enqueue(Event.REQUEST))
            token = codec.encode_hint(replace(pending, acknowledged=True))
            with patch.object(process, "identify", return_value=Unknown("unavailable")):
                self.assertEqual(reconcile(server, "manual", budget=0).deferred, 1)
                self.assertEqual(reconcile(server, "follow", budget=0).deferred, 0)
                self.assertEqual(inventory.read_pane(server, "%0").inbox, token)
            with patch.object(inventory, "read", return_value=[]):
                self.assertEqual(reconcile(server, "manual").stale, 2)
            self.assertEqual(inventory.read_pane(server, "%0").inbox, token)
            reconcile(server, "follow")
            self.assertEqual(inventory.read_pane(server, "%0").mark, "W")

    def test_reload_keeps_verified_state_and_pending_events_until_disable(self) -> None:
        self.s.run("split-window", "-d", "sleep 600", ";", "split-window", "-d", "sleep 600")
        for pane in ("%0", "%1", "%2"):
            self.s.agent("codex", "agent", pane)
        self.s.run("set", "-g", "@agent-monitor-side-start", "off", ";", "set", "-s", "@am_epoch", "a" * 24)
        server = Server.connect(self.s.socket)
        for pane, event in (("%0", Event.REQUEST), ("%1", Event.STOP), ("%2", Event.REQUEST)):
            self.s.enqueue(Event.PROMPT, pane)
            self.s.enqueue(event, pane)
        with server.writer():
            reconcile(server, "manual")
        before = {row.ref.pane: row.state for row in inventory.rows(server)}
        self.assertEqual({pane: state.mark for pane, state in before.items()}, {"%0": "W", "%1": "D", "%2": "W"})
        self.s.enqueue(Event.STOP, "%0")
        self.s.agent("codex", "replacement", "%2")
        self.s.cli("install")
        self.s.cli("scan")
        rows = {row.ref.pane: row for row in inventory.rows(server)}
        self.assertEqual({pane: row.ref.mark for pane, row in rows.items()}, {"%0": "D", "%1": "D", "%2": ""})
        self.assertEqual(rows["%1"].state, before["%1"])
        self.assertEqual(rows["%2"].state.rule, "no-hook")
        self.s.cli("disable")
        self.assertEqual([(ref.record, ref.mark, ref.inbox) for ref in inventory.read(server)], [("", "", "")] * 3)

    def test_reload_discards_old_records_preserving_matching_labels(self) -> None:
        self.s.agent("codex", "agent")
        self.s.run("set", "-s", "@am_epoch", "a" * 24)
        server = Server.connect(self.s.socket)
        self.s.enqueue(Event.REQUEST)
        with server.writer():
            reconcile(server, "manual")
            state = inventory.rows(server)[0].state
            self.assertEqual(state.mark, "W")
            label = state.label_prefix + "label"
            self.s.run("set", "-p", "@am_label", label, ";", "set", "-p", "@am_record", "v1_legacy")
        self.s.cli("install")
        self.s.cli("scan")
        row, = inventory.rows(Server.connect(self.s.socket))
        self.assertEqual((row.state.rule, row.ref.inbox, row.ref.mark, row.ref.label), ("no-hook", "", "", label))

    def test_cursor(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        with server.writer():
            self.assertEqual(reconcile(server, "manual", budget=0).deferred, 1)
            first = self.s.run("show", "-sv", "@am_cursor")
            self.assertTrue(first)
            self.s.run("set", "-pt", first, "@am_record", "remaining")
            with patch.object(codec, "decode", wraps=codec.decode) as decode:
                self.assertEqual(reconcile(server, "follow", budget=0).deferred, 0)
            decode.assert_called_once_with("remaining")
            self.assertFalse(self.s.run("show", "-sqv", "@am_cursor"))

    def test_stopped_agent_reports_process_evidence(self) -> None:
        self.s.agent("codex", "agent")
        self.s.run("respawn-pane", "-kt", "%0", '"$HOME/codex" "$HOME/%0"; :')
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        self.s.enqueue(Event.REQUEST)
        self.s.cli("scan")
        refs = inventory.read(server)
        self.assertEqual(refs[0].mark, "W")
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
        self.assertEqual(inventory.read(server)[0].record, refs[0].record)
        with server.writer():
            pending = codec.decode_hint(self.s.enqueue(Event.REQUEST))
            token = codec.encode_hint(replace(pending, acknowledged=True))
            os.kill(owner.pid, signal.SIGSTOP)
            try:
                reconcile(server, "event")
                self.assertEqual(inventory.read(server)[0].inbox, token)
            finally:
                os.kill(owner.pid, signal.SIGCONT)
            reconcile(server, "event")
            row, = inventory.rows(server)
            self.assertFalse(row.ref.inbox)
            self.assertEqual(row.state.mark, "W")
