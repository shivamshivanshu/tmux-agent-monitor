import unittest
from dataclasses import replace
from unittest.mock import patch

from monitor import alerts, scan, schedule, wezterm
from monitor.model import Phase, Row
from monitor.notify import ALERT_OWNER
from monitor.tmux import Server, TmuxError
from tests.support import WAIT, WORK, TmuxTest
from tests.test_wezterm_publisher import SERVER_ID, row

OSC = b"\x1b]9;"


def prompt(number: int = 1, **changes) -> Row:
    item = row(number, Phase.WAITING)
    return replace(item, state=replace(item.state, source="screen", **changes))


class PolicyTest(unittest.TestCase):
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
