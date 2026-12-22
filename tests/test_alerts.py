import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from monitor import alerts, process, scan, schedule, wezterm
from monitor.model import Event, Phase, Row, Unknown
from monitor.notify import ALERT_OWNER
from monitor.tmux import Server, TmuxError
from tests.support import TmuxTest
from tests.test_wezterm_publisher import SERVER_ID, row

OSC = b"\x1b]9;"


def prompt(number: int = 1, **changes) -> Row:
    item = row(number, Phase.WAITING)
    return replace(item, state=replace(item.state, source="hook", **changes))


class PolicyTest(unittest.TestCase):
    def test_continuous_wait_keeps_deadline_across_inbox_and_reason_change(self) -> None:
        ask = prompt()
        pending, _ = alerts.advance({}, [ask], SERVER_ID, 1000)
        repeat = replace(ask, ref=replace(ask.ref, inbox="duplicate"))
        self.assertEqual(alerts.advance(pending, [repeat], SERVER_ID, 2000), (pending, []))
        question = prompt(rule="question")
        sent, due = alerts.advance(pending, [question], SERVER_ID, 2001)
        self.assertEqual(due, [question])
        self.assertEqual(alerts.advance(sent, [ask], SERVER_ID, 4000), (sent, []))

    def test_episodes_and_coalescing(self) -> None:
        asks = [prompt(), prompt(2, rule="question")]
        old, due = alerts.advance(None, asks, SERVER_ID, 1000)
        self.assertFalse(due)
        self.assertEqual(alerts.advance(old, asks, SERVER_ID, 4000), (old, []))
        different = [prompt(since=100)]
        pending, _ = alerts.advance(old, different, SERVER_ID, 5000)
        self.assertEqual(alerts.advance(pending, different, SERVER_ID, 6000)[1], different)
        clear, _ = alerts.advance(old, [row(1, Phase.WORKING)], SERVER_ID, 5000)
        pending, due = alerts.advance(clear, asks, SERVER_ID, 6000)
        self.assertFalse(due)
        self.assertEqual(alerts.advance(pending, asks, SERVER_ID, 6999), (pending, []))
        sent, due = alerts.advance(pending, asks, SERVER_ID, 7000)
        self.assertEqual(due, asks)
        self.assertEqual(alerts.toast(due), OSC + b"2 agents need input or approval\a")
        self.assertEqual(alerts.toast(due[1:]), OSC + b"Codex needs input\a")
        self.assertEqual(alerts.advance(sent, asks, SERVER_ID, 9000), (sent, []))
        changed = [prompt(since=101)]
        pending, _ = alerts.advance(sent, changed, SERVER_ID, 10000)
        self.assertEqual(alerts.advance(pending, changed, SERVER_ID, 11000)[1], changed)

    def test_generic_reclassification_and_uncertainty(self) -> None:
        watch, _ = alerts.advance({}, [prompt(rule="generic")], SERVER_ID, 1000)
        pending, due = alerts.advance(watch, [prompt()], SERVER_ID, 3000)
        self.assertFalse(due)
        self.assertEqual(alerts.advance(pending, [prompt()], SERVER_ID, 4000)[1], [prompt()])
        for blocked in (row(1, Phase.UNKNOWN), row(1, Phase.SUSPENDED)):
            watch, due = alerts.advance(pending, [blocked], SERVER_ID, 4000)
            self.assertFalse(due)
            for now in (5000, 9000):
                watch, due = alerts.advance(watch, [prompt()], SERVER_ID, now)
                self.assertFalse(due)
            renewed = [prompt(since=100)]
            watch, due = alerts.advance(watch, renewed, SERVER_ID, 10000)
            self.assertFalse(due)
            self.assertEqual(alerts.advance(watch, renewed, SERVER_ID, 11000)[1], renewed)

    def test_watch_token_compatibility(self) -> None:
        a, b, c, d = (letter * 24 for letter in "abcd")
        token = f"{SERVER_ID} 1234 {a},-,-,0 {b},{a},pending,0 {c},{b},question,1111 {d},{c},-,0"
        watch = alerts.previous(token, SERVER_ID, 1500)
        self.assertEqual(watch, {a: alerts.BLOCKED, b: alerts.AlertState(a, "pending"),
                                 c: alerts.AlertState(b, "question", 1111), d: alerts.AlertState(c)})
        self.assertEqual(alerts.watch_token(SERVER_ID, 1234, watch), token)

    def test_recovery(self) -> None:
        token = SERVER_ID + " 1000"
        self.assertEqual(alerts.previous(token, SERVER_ID, 30999), {})
        self.assertIsNone(alerts.previous(token, SERVER_ID, 31000))
        self.assertIsNone(alerts.previous(token, SERVER_ID, 999))
        self.assertIsNone(alerts.previous(token, "0" * 24, 2000))
        self.assertIsNone(alerts.previous(token + " bad", SERVER_ID, 2000))


class AlertTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        # These tests check decisions. A loaded machine must not turn them into deadline tests.
        self.enterContext(patch.object(wezterm, "BUDGET", 2))
        self.s.run("set", "-s", "@am_epoch", "a" * 24, ";", "set", "-s", "@am_backend", "poll")
        self.server = Server.connect(self.s.socket)
        self.client = self.s.attach()
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "fixture", "%1")
        self.s.enqueue(Event.REQUEST, "%1")
        with self.server.writer():
            scan.reconcile(self.server, "manual")
        wezterm.configure(self.server, "summary", self.client.name)
        self.client.read_until(wezterm.PREFIX)

    def fire(self, now: int) -> bytes:
        with patch.object(schedule, "arm"), patch.object(schedule, "watch"), patch("time.time", return_value=now):
            schedule.fire(Server.connect(self.s.socket), "manual", "")
        return self.client.read()

    def prepare(self) -> None:
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        self.assertNotIn(OSC, self.fire(100))
        self.assertNotIn(OSC, self.fire(102))
        self.s.enqueue(Event.TOOL, "%1")
        self.assertNotIn(OSC, self.fire(103))
        self.s.enqueue(Event.REQUEST, "%1")
        self.assertNotIn(OSC, self.fire(104))

    def test_hidden_prompt_and_single_destination(self) -> None:
        other = self.s.attach()
        self.s.cli("wezterm", "summary", "--client", other.name)
        self.prepare()
        with self.assertRaises(TmuxError):
            alerts.configure(self.server, "on", other.name, True)
        self.assertIn(OSC + b"Codex needs approval\a", self.fire(105))
        self.assertNotIn(OSC, self.fire(107))
        self.assertNotIn(OSC, other.read())
        self.s.cli("wezterm", "off", "--client", self.client.name)
        self.s.cli("wezterm", "summary", "--client", self.client.name)
        self.assertFalse(any(a.alerts for a in wezterm.load(self.server).clients))
        self.assertEqual(self.s.run("show", "-sqv", ALERT_OWNER), "monitor")

    def test_confirmation_requires_a_settled_snapshot(self) -> None:
        with self.server.writer():
            due = wezterm.snapshot(self.server)
            self.assertEqual(len(due), 1)
            self.assertEqual(alerts.confirm(self.server, due), due)
            self.s.run("set", "-s", "@am_scan_clean", "0")
            self.assertEqual(alerts.confirm(self.server, due), [])

    def test_unverified_owner_does_not_consume_other_alerts(self) -> None:
        self.prepare()
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "fixture", "%2")
        self.s.enqueue(Event.REQUEST, "%2")
        self.assertNotIn(OSC, self.fire(104))
        identify = process.identify

        def fail_first(ref, owners):
            return Unknown("unavailable") if ref.pane == "%1" else identify(ref, owners)

        with self.server.writer(), patch("time.time", return_value=105), patch.object(process, "identify", fail_first):
            alerts.poll(self.server, full=True)
        self.assertIn(OSC + b"Codex needs approval\a", self.client.read())
        self.assertNotIn(OSC, self.fire(106))

    def test_timeout_before_an_alert_is_recorded_retries_it_once(self) -> None:
        self.prepare()
        with (self.server.writer(), patch("time.time", return_value=105),
              patch.object(alerts, "confirm", side_effect=TmuxError("report timeout"))):
            self.assertTrue(alerts.poll(self.server, full=True))
        self.assertNotIn(OSC, self.client.read())
        self.assertEqual(self.fire(106).count(OSC), 1)
        self.assertNotIn(OSC, self.fire(107))

    def test_slow_checks_leave_the_full_delivery_budget(self) -> None:
        self.prepare()
        confirm = alerts.confirm
        remaining = []

        def slow_confirm(server: Server, due: list[Row]) -> list[Row]:
            confirmed = confirm(server, due)
            time.sleep(wezterm.BUDGET * 0.3)
            return confirmed

        def deliver(server: Server, *args) -> int:
            remaining.append(server.deadline - time.monotonic())
            return 0

        with (self.server.writer(), patch("time.time", return_value=105), patch.object(alerts, "confirm", slow_confirm),
              patch.object(wezterm, "deliver", deliver)):
            alerts.poll(self.server, full=True)
        self.assertGreater(remaining[0], wezterm.BUDGET * 0.6)

    def test_confirmation_stops_at_the_shared_deadline(self) -> None:
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "fixture", "%2")
        self.s.enqueue(Event.REQUEST, "%2")
        self.fire(104)
        due = wezterm.snapshot(self.server)
        self.assertEqual(len(due), 2)
        server = replace(self.server, deadline=wezterm.BUDGET)
        with patch("monitor.tmux.time") as clock, patch.object(process, "identify") as identify:
            clock.monotonic.return_value = 0

            def expire(*args):
                clock.monotonic.return_value = wezterm.BUDGET
                return Unknown("unavailable")

            identify.side_effect = expire
            with self.assertRaisesRegex(TmuxError, "report timeout"):
                alerts.confirm(server, due)
            identify.assert_called_once()

    def test_stale_commit_and_auto_approval(self) -> None:
        self.prepare()
        due = wezterm.snapshot(self.server)
        self.s.enqueue(Event.TOOL, "%1")
        with self.server.writer(), patch("time.time", return_value=105):
            self.assertEqual(alerts.confirm(self.server, due), [])
            alerts.poll(self.server, full=True)
        self.assertNotIn(OSC, self.client.read())
        self.assertNotIn(OSC, self.fire(106))

    def test_duplicate_at_delivery_keeps_original_grace_deadline(self) -> None:
        self.prepare()
        writer = Server.writer
        submitted = False

        def submit_before_lock(server: Server, *, inbox: bool = False):
            nonlocal submitted
            if inbox and not submitted:
                submitted = True
                self.s.enqueue(Event.REQUEST, "%1")
            return writer(server, inbox=inbox)

        with self.server.writer(), patch("time.time", return_value=105), patch.object(Server, "writer", submit_before_lock):
            alerts.poll(self.server, full=True)
        self.assertTrue(submitted)
        self.assertNotIn(OSC, self.client.read())
        self.assertEqual(self.fire(105).count(OSC), 1)
        self.assertNotIn(OSC, self.fire(106))

    def test_confirmation_requires_same_active_identity_and_record(self) -> None:
        due = wezterm.snapshot(self.server)
        item, = due
        owner = process.identify(item.ref, process.snapshot([item.ref]))
        for invalid in (replace(owner, stopped=True), replace(owner, fingerprint="f" * 32)):
            with patch.object(process, "identify", return_value=invalid):
                self.assertEqual(alerts.confirm(self.server, due), [])
        self.s.enqueue(Event.REQUEST, "%1")
        self.fire(100)
        self.assertEqual(alerts.confirm(self.server, due), [])
        new = wezterm.snapshot(self.server)
        self.s.agent("codex", "replacement", "%1")
        self.assertEqual(alerts.confirm(self.server, new), [])

    def test_duplicates_and_coalesced_renewals_without_preview(self) -> None:
        with patch.object(Server, "preview", side_effect=AssertionError):
            self.prepare()
            self.s.enqueue(Event.REQUEST, "%1")
            self.assertIn(OSC, self.fire(105))
            self.s.enqueue(Event.REQUEST, "%1")
            self.assertNotIn(OSC, self.fire(106))
            for now, event, turn in ((107, Event.TOOL, "1"), (110, Event.PROMPT, "2")):
                self.s.enqueue(event, "%1", turn=turn)
                self.s.enqueue(Event.REQUEST, "%1", turn=turn)
                self.assertNotIn(OSC, self.fire(now))
                self.assertEqual(self.fire(now + 1).count(OSC), 1)
                self.assertNotIn(OSC, self.fire(now + 2))

    def test_terminal_events_cancel_grace_and_only_stop_sets_unread(self) -> None:
        self.prepare()
        for now, event in enumerate((Event.STOP, Event.INTERRUPT, Event.END), 105):
            if now > 105:
                self.s.enqueue(Event.PROMPT, "%1", turn=str(now))
                self.s.enqueue(Event.REQUEST, "%1", turn=str(now))
                self.assertNotIn(OSC, self.fire(now - 1))
            self.s.enqueue(event, "%1", turn="1" if now == 105 else str(now))
            self.assertNotIn(OSC, self.fire(now))
            current, = wezterm.snapshot(self.server)
            self.assertEqual(current.state.phase, Phase.IDLE)
            self.assertEqual(current.state.unread, event == Event.STOP)

    def test_partial_write_revokes_and_busy_never_retries(self) -> None:
        self.prepare()
        write = wezterm.write_frame

        written = 0

        def send_alert(server, feed, entry, frame):
            return written if frame.startswith(OSC) else write(server, feed, entry, frame)

        with patch.object(wezterm, "write_frame", side_effect=send_alert) as send:
            self.fire(105)
            self.assertEqual(sum(call.args[-1].startswith(OSC) for call in send.call_args_list), 1)
        self.assertNotIn(OSC, self.fire(106))
        self.s.enqueue(Event.TOOL, "%1")
        self.fire(107)
        self.s.enqueue(Event.REQUEST, "%1")
        self.fire(108)
        written = 1
        with patch.object(wezterm, "write_frame", side_effect=send_alert):
            self.fire(109)
        self.assertFalse(wezterm.load(self.server).clients)

    def test_unverified_first_wait_after_enrollment_recovers_silently(self) -> None:
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        self.assertNotIn(OSC, self.fire(100))
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "new", "%2")
        self.s.enqueue(Event.REQUEST, "%2")
        with patch.object(process, "identify", return_value=Unknown("unavailable")):
            self.assertNotIn(OSC, self.fire(101))
        self.assertNotIn(OSC, self.fire(102))
        self.assertNotIn(OSC, self.fire(103))
        self.s.enqueue(Event.TOOL, "%2")
        self.s.enqueue(Event.REQUEST, "%2")
        self.assertNotIn(OSC, self.fire(104))
        self.assertEqual(self.fire(105).count(OSC), 1)

    def test_deferred_scan_keeps_unverified_wait_silent(self) -> None:
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        self.fire(100)
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "new", "%2")
        self.s.enqueue(Event.REQUEST, "%2")
        with (self.server.writer(), patch.object(process, "identify", return_value=Unknown("unavailable")),
              patch("time.time", return_value=101)):
            self.assertGreater(scan.reconcile(self.server, "manual", budget=0).deferred, 0)
            self.assertFalse(alerts.poll(self.server, full=True))
        self.s.enqueue(Event.REQUEST, "%2")
        self.assertNotIn(OSC, self.fire(102))
        self.assertNotIn(OSC, self.fire(103))
        self.s.enqueue(Event.TOOL, "%2")
        self.s.enqueue(Event.REQUEST, "%2")
        self.assertNotIn(OSC, self.fire(104))
        self.assertEqual(self.fire(105).count(OSC), 1)

    def test_enrollment_silences_unverified_waits_without_matching_records(self) -> None:
        self.s.agent("codex", "replacement", "%1")
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "new", "%2")
        for pane in ("%1", "%2"):
            self.s.enqueue(Event.REQUEST, pane)
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        with patch.object(process, "identify", return_value=Unknown("unavailable")):
            self.assertNotIn(OSC, self.fire(100))
            self.assertNotIn(OSC, self.fire(101))
            held, = wezterm.snapshot(self.server)
            self.assertEqual((held.ref.pane, held.state.phase), ("%1", Phase.UNKNOWN))
        self.assertNotIn(OSC, self.fire(102))
        self.assertEqual([r.state.mark for r in wezterm.snapshot(self.server)], ["W", "W"])
        self.assertNotIn(OSC, self.fire(103))
        self.s.enqueue(Event.TOOL, "%1")
        self.s.enqueue(Event.REQUEST, "%1")
        self.s.agent("codex", "next owner", "%2")
        self.s.enqueue(Event.REQUEST, "%2")
        self.assertNotIn(OSC, self.fire(104))
        self.assertIn(OSC + b"2 agents need input or approval\a", self.fire(105))
        self.assertNotIn(OSC, self.fire(106))

    def test_deferred_baseline_and_clock_rollback(self) -> None:
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        with self.server.writer(), patch("time.time", return_value=100):
            scan.reconcile(self.server, "manual", budget=0)
            alerts.poll(self.server, full=True)
            scan.reconcile(self.server, "follow")
            alerts.poll(self.server, full=False)
            self.assertIsNotNone(alerts.previous(self.s.run("show", "-sqv", alerts.WATCH),
                                                 wezterm.load(self.server).server_id, 100000))
        with self.server.writer(), patch("time.time", return_value=99):
            alerts.poll(self.server, full=False)
        self.assertEqual(self.s.run("show", "-sqv", alerts.WATCH), alerts.BASELINE)

    def test_invalid_consent_actions_leave_options_unchanged(self) -> None:
        self.prepare()

        def options():
            return [self.s.run("show", "-sqv", option) for option in (wezterm.OPTION, alerts.WATCH, ALERT_OWNER)]

        before = options()
        with self.assertRaises(TmuxError):
            wezterm.configure(self.server, "writing", self.client.name)
        with self.assertRaises(TmuxError):
            alerts.configure(self.server, "invalid", None, False)
        self.assertEqual(options(), before)

    def assert_destination(self, owner: str, selected: bool) -> None:
        self.assertEqual(self.s.run("show", "-sqv", ALERT_OWNER), owner)
        entry, = wezterm.load(self.server).clients
        self.assertEqual(entry.alerts, selected)

    def test_failed_save_after_write(self) -> None:
        save = wezterm.save

        def fail_after_write(server, feed):
            save(server, feed)
            if feed.clients[0].alerts:
                raise TmuxError("lost save reply")

        with patch.object(wezterm, "save", fail_after_write), self.assertRaises(TmuxError):
            alerts.configure(self.server, "on", self.client.name, True)
        self.assert_destination("", False)
        alerts.configure(self.server, "on", self.client.name, True)
        self.assert_destination("monitor", True)

    def test_failed_live_verification_after_off(self) -> None:
        alerts.configure(self.server, "on", self.client.name, True)
        alerts.configure(self.server, "off", None, False)
        subscriptions = wezterm.subscriptions

        def missing_destination(server):
            feed, clients = subscriptions(server)
            return feed, () if clients[0].alerts else clients

        with patch.object(wezterm, "subscriptions", missing_destination), self.assertRaisesRegex(TmuxError, "destination"):
            alerts.configure(self.server, "on", self.client.name, True)
        self.assert_destination("monitor", False)
        alerts.configure(self.server, "on", self.client.name, True)
        self.assert_destination("monitor", True)

    def test_rejected_owner_publication(self) -> None:
        publish = Server.publish
        call = Server.call
        reads = 0

        def reject_owner(server, *commands, **options):
            if not any(ALERT_OWNER in command for command in commands):
                publish(server, *commands, **options)

        def read_once(server, *args):
            nonlocal reads
            if args == ("show", "-sqv", ALERT_OWNER):
                reads += 1
                if reads > 1:
                    raise TmuxError("second read failed")
            return call(server, *args)

        with patch.object(Server, "publish", reject_owner), patch.object(Server, "call", read_once), \
                self.assertRaises(TmuxError):
            alerts.configure(self.server, "on", self.client.name, True)
        self.assertEqual(reads, 1)
        self.assert_destination("", False)
        alerts.configure(self.server, "on", self.client.name, True)
        self.assert_destination("monitor", True)

    def test_lost_owner_readback_retains_destination(self) -> None:
        call = Server.call

        def lose_reply(server, *args):
            result = call(server, *args)
            if args == ("show", "-sqv", ALERT_OWNER) and result == "monitor":
                raise TmuxError("lost owner reply")
            return result

        with patch.object(Server, "call", lose_reply), self.assertRaises(TmuxError):
            alerts.configure(self.server, "on", self.client.name, True)
        self.assert_destination("monitor", True)

    def test_consent_and_rollback(self) -> None:
        self.s.cli("alerts", "off")
        with self.assertRaises(TmuxError):
            alerts.configure(self.server, "on", self.client.name, False)
        self.assertFalse(self.s.run("show", "-sqv", ALERT_OWNER))
        self.prepare()
        self.s.cli("alerts", "off")
        self.assertNotIn(OSC, self.fire(105))
        self.assertEqual(self.s.run("show", "-sqv", ALERT_OWNER), "monitor")
        self.s.cli("disable")
        self.s.cli("alerts", "restore-hooks")
        self.assertFalse(self.s.run("show", "-sqv", ALERT_OWNER))
