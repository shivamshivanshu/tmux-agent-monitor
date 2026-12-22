import unittest
from dataclasses import replace
from unittest.mock import patch

from monitor import alerts, reduce, report, scan, schedule, wezterm
from monitor.model import Event, Evidence, Hint, Identity, Phase, Row
from monitor.notify import ALERT_OWNER
from monitor.tmux import Server, TmuxError
from tests.support import WAIT, WORK, TmuxTest
from tests.test_wezterm_publisher import SERVER_ID, row

OSC = b"\x1b]9;"


def prompt(number: int = 1, **changes) -> Row:
    item = row(number, Phase.WAITING)
    return replace(item, state=replace(item.state, source="screen", **changes))


class PolicyTest(unittest.TestCase):
    def test_tool_enriches_a_delivered_wait_until_a_new_prompt(self) -> None:
        ask = prompt(session="")
        state = ask.state
        owner = Identity(state.kind, state.fingerprint, 1, 1, "native")
        wait = Evidence(Phase.WAITING, "question")
        pending, _ = alerts.advance({}, [ask], SERVER_ID, 1000)
        sent, due = alerts.advance(pending, [ask], SERVER_ID, 2000)
        self.assertEqual(due, [ask])
        notice = wezterm.notice_id(SERVER_ID, ask)

        tool = Hint("epoch", owner.fingerprint, owner.kind, 3_000_000_000, Event.TOOL, "s", "t")
        enriched = reduce.step(state, owner, wait, 3, False, 103, report.merge(state, None, tool))
        self.assertEqual((enriched.revision, enriched.session, enriched.turn), (tool.revision, "s", "t"))
        self.assertEqual(enriched.since, state.since)
        current = replace(ask, state=enriched)
        self.assertEqual(wezterm.notice_id(SERVER_ID, current), notice)
        for now in (3000, 4000):
            self.assertEqual(alerts.advance(sent, [current], SERVER_ID, now), (sent, []))

        new = replace(tool, revision=4_000_000_000, event=Event.PROMPT, turn="")
        opened = report.merge(enriched, None, new)
        merged = report.merge(enriched, opened, replace(tool, revision=5_000_000_000))
        self.assertTrue(merged.opened)
        self.assertEqual((merged.session, merged.turn), (enriched.session, enriched.turn))
        for hint in (merged, replace(merged, opened=False, session="new"), replace(merged, opened=False, turn="new")):
            fresh = reduce.step(enriched, owner, wait, 5, False, 105, hint)
            self.assertNotEqual(wezterm.notice_id(SERVER_ID, replace(ask, state=fresh)), notice)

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
        question = [prompt(rule="question")]
        changed, due = alerts.advance(pending, question, SERVER_ID, 4000)
        self.assertFalse(due)
        self.assertEqual(alerts.advance(changed, question, SERVER_ID, 5000)[1], question)
        for uncertain in (prompt(uncertain=4), row(1, Phase.UNKNOWN), row(1, Phase.SUSPENDED)):
            watch, due = alerts.advance(changed, [uncertain], SERVER_ID, 5000)
            self.assertFalse(due)
            for now in (6000, 9000):
                watch, due = alerts.advance(watch, question, SERVER_ID, now)
                self.assertFalse(due)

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
        self.s.run("set", "-s", "@am_epoch", "a" * 24, ";", "set", "-s", "@am_backend", "poll")
        self.server = Server.connect(self.s.socket)
        self.client = self.s.attach()
        self.s.run("new-window", "-d", "sleep 600")
        self.frame = self.s.agent("codex", WAIT, "%1")
        with self.server.writer():
            scan.reconcile(self.server, "manual")
        self.s.cli("wezterm", "summary", "--client", self.client.name)
        self.client.read_until(wezterm.PREFIX)

    def fire(self, now: int) -> bytes:
        with patch.object(schedule, "arm"), patch.object(schedule, "watch"), patch("time.time", return_value=now):
            schedule.fire(Server.connect(self.s.socket), "manual", "")
        return self.client.read()

    def show(self, text: str) -> None:
        self.frame.write_text(text)
        self.s.capture_until("%1", text.splitlines()[0])

    def prepare(self) -> None:
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        self.assertNotIn(OSC, self.fire(100))
        self.assertNotIn(OSC, self.fire(102))
        self.show(WORK)
        self.assertNotIn(OSC, self.fire(103))
        self.show(WAIT)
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

    def test_one_failed_final_capture_does_not_consume_other_alerts(self) -> None:
        self.prepare()
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", WAIT, "%2")
        self.assertNotIn(OSC, self.fire(104))
        observe = scan.observe

        def fail_first(server, ref, owner):
            if ref.pane == "%1":
                raise TmuxError("capture unavailable")
            return observe(server, ref, owner)

        with self.server.writer(), patch("time.time", return_value=105), patch.object(scan, "observe", fail_first):
            alerts.poll(self.server, full=True)
        self.assertIn(OSC + b"Codex needs approval\a", self.client.read())
        self.assertNotIn(OSC, self.fire(106))

    def test_confirmation_stops_at_the_shared_deadline(self) -> None:
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", WAIT, "%2")
        self.fire(104)
        due = wezterm.snapshot(self.server)
        self.assertEqual(len(due), 2)
        server = replace(self.server, deadline=wezterm.BUDGET)
        with patch("monitor.tmux.time") as clock, patch("monitor.tmux.bounded_read") as capture, \
                patch.object(scan, "observe", wraps=scan.observe) as observe:
            clock.monotonic.return_value = 0

            def expire(*args, **kwargs):
                clock.monotonic.return_value = wezterm.BUDGET
                raise TmuxError("capture timeout")

            capture.side_effect = expire
            with self.assertRaisesRegex(TmuxError, "report timeout"):
                alerts.confirm(server, due)
            observe.assert_called_once()
            self.assertEqual(capture.call_args.kwargs["timeout"], wezterm.BUDGET)

    def test_stale_commit_and_auto_approval(self) -> None:
        self.prepare()
        self.show(WORK)
        with self.server.writer(), patch("time.time", return_value=105):
            self.assertFalse(alerts.poll(self.server, full=True))
        self.assertNotIn(OSC, self.client.read())
        self.assertNotIn(OSC, self.fire(106))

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
        self.show(WORK)
        self.fire(107)
        self.show(WAIT)
        self.fire(108)
        written = 1
        with patch.object(wezterm, "write_frame", side_effect=send_alert):
            self.fire(109)
        self.assertFalse(wezterm.load(self.server).clients)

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

        def reject_owner(server, *commands):
            if not any(ALERT_OWNER in command for command in commands):
                publish(server, *commands)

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
