import base64
import errno
import json
import os
import re
import select
import struct
import subprocess
import sys
import time
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import replace
from pathlib import Path
from unittest.mock import DEFAULT, patch

from monitor import codec, inventory, scan, schedule, wezterm
from monitor.model import Event, Kind, PaneRef, PaneState, Phase, Row
from monitor.tmux import Server, TmuxError, TmuxTimeout
from tests.support import Terminal, TmuxTest, eventually

SERVER_ID = "0123456789abcdef01234567"


def decode(frame: bytes) -> dict:
    return json.loads(base64.b64decode(frame.removeprefix(wezterm.PREFIX).removesuffix(b"\a"), validate=True))


def row(number: int, phase: Phase, since: float = 99, rule: str = "approval", unread: bool = False) -> Row:
    ref = PaneRef(f"%{number}", (), 0, "/dev/secret", 12345, 100, 35, False, label="secret")
    state = PaneState("f" * 32, Kind.CODEX, phase, unread, since, "secret", rule, session="d" * 32)
    return Row(ref, state)


class FramesTest(unittest.TestCase):
    def test_contract(self) -> None:
        rows = [row(1, Phase.IDLE, 95, unread=True), row(2, Phase.WORKING),
                row(3, Phase.WAITING, 100.1, "generic"), row(4, Phase.WAITING, 96.5, "secret"),
                row(5, Phase.SUSPENDED), row(6, Phase.UNKNOWN), row(7, Phase.IDLE)]
        actual = wezterm.frames(rows, SERVER_ID, 3, 100)
        fixtures = Path(__file__).parents[1] / "docs" / "fixtures"
        for mode in ("summary", "detail"):
            self.assertTrue(actual[mode].startswith(b"\033]1337;SetUserVar=TMUX_AGENT_DESK_V1="))
            self.assertTrue(actual[mode].endswith(b"\a"))
            expected = json.loads((fixtures / f"agent-feed-{mode}.json").read_text())
            self.assertEqual(decode(actual[mode]), expected)
            for secret in ("secret", "12345,", "/dev/", "f" * 32, "d" * 32):
                self.assertNotIn(secret, json.dumps(expected))
        just_now = decode(wezterm.frames([rows[2]], SERVER_ID, 4, 100)["summary"])
        self.assertIsNone(just_now["oldest_running_s"])
        self.assertEqual(just_now["oldest_waiting_s"], 0)
        self.assertIsNone(just_now["oldest_unread_s"])

    def test_notice_identity(self) -> None:
        def episode(since: float, reason: str, seq: int) -> str:
            wait = row(1, Phase.WAITING, since, reason)
            return decode(wezterm.frames([wait], SERVER_ID, seq, 100 + seq)["detail"])["rows"][0]["notice_id"]

        first = episode(99.1, "generic", 1)
        self.assertEqual(first, episode(99.1, "permission", 2))
        self.assertNotEqual(first, episode(99.2, "permission", 3))

    def test_terminal_budget_preserves_priority_and_counts(self) -> None:
        rows = [row(i, Phase.WAITING, since=i) for i in range(12, 0, -1)]
        full = wezterm.frames(rows, SERVER_ID, 3, 100)["detail"]
        budget = wezterm.DARWIN_TTY_CAPACITY
        self.assertGreater(len(full), budget)
        limited = wezterm.frames(rows, SERVER_ID, 3, 100, max_frame=budget)["detail"]
        self.assertLessEqual(len(limited), budget)
        detail = decode(limited)
        visible = len(detail["rows"])
        self.assertGreater(visible, 0)
        with patch.object(wezterm, "MAX_ROWS", visible + 1):
            self.assertGreater(len(wezterm.frames(rows, SERVER_ID, 3, 100)["detail"]), budget)
        self.assertEqual(detail["rows"], decode(full)["rows"][:visible])
        self.assertEqual((detail["total"], detail["waiting"], detail["omitted"]), (12, 12, 12 - visible))
        self.assertEqual(wezterm.frames(rows, SERVER_ID, 3, 100, max_frame=len(limited))["detail"], limited)
        shorter = wezterm.frames(rows, SERVER_ID, 3, 100, max_frame=len(limited) - 1)["detail"]
        self.assertEqual(len(decode(shorter)["rows"]), visible - 1)

    def test_summary_skips_detail_sorting(self) -> None:
        rows = [row(1, Phase.WAITING)]
        summary = wezterm.frames(rows, SERVER_ID, 1, 100)["summary"]
        with patch.object(wezterm.navigate, "priority", side_effect=AssertionError):
            actual = wezterm.frames(rows, SERVER_ID, 1, 100, include_detail=False)
        self.assertEqual(actual, {"summary": summary})

    def test_priority_bounds_and_fallback(self) -> None:
        rows = [row(n, Phase.WAITING, rule="permission") for n in range(18, 0, -1)]

        def build() -> dict[str, bytes]:
            return wezterm.frames(rows, SERVER_ID, wezterm.MAX_SEQ, 2**40)

        output = build()
        self.assertLessEqual(len(output["detail"]) - len(wezterm.CLEAR), 3072)
        detail = decode(output["detail"])
        visible = len(detail["rows"])
        self.assertTrue(0 < visible <= 12)
        self.assertEqual((detail["waiting"], detail["total"], detail["omitted"]), (18, 18, 18 - visible))
        self.assertEqual([r["id"] for r in detail["rows"]],
                         [wezterm.digest((SERVER_ID, r.key)) for r in rows[::-1][:visible]])
        self.assertEqual(detail["oldest_waiting_s"], 2**31 - 1)
        with patch.object(wezterm, "MAX_VALUE", 400):
            self.assertEqual(build()["detail"], output["summary"])


def messages(data: bytes) -> list[dict | None]:
    return [decode(value) if value else None
            for value in re.findall(re.escape(wezterm.PREFIX) + b"([^\a]*)\a", data)]


def read(client: Terminal) -> list[dict | None]:
    return messages(client.read(0.05))


def read_during(action: Callable[[], object], *clients: Terminal) -> list[list[dict | None]]:
    buffers = [bytearray() for _ in clients]
    masters = [client.master for client in clients]
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(action)
        while not task.done():
            ready, _, _ = select.select(masters, [], [], 0.01)
            for client, data in zip(clients, buffers):
                if client.master in ready:
                    data.extend(client.read(0))
        task.result()
    return [messages(bytes(data) + client.read(0.05)) for client, data in zip(clients, buffers)]


class PublisherTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        # Keep the worker asleep until a test explicitly installs it.
        self.s.run("set", "-s", "@am_epoch", "a" * 24, ";", "set", "-s", "@am_backend", "poll")
        self.server = Server.connect(self.s.socket)
        self.client = self.s.attach()

    def opt(self, mode: str, client: Terminal | None = None) -> str:
        return wezterm.configure(self.server, mode, (client or self.client).name)

    def fire(self, period: int = 0) -> None:
        server = Server.connect(self.s.socket)
        with server.writer():
            wezterm.publish(server, period)

    def scan(self, budget: float = 1) -> scan.ScanStats:
        with self.server.writer():
            return scan.reconcile(self.server, "manual", budget)

    def test_partial_stale_prefix_and_recovery(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.s.agent("codex", "fixture")
        self.s.enqueue(Event.REQUEST)
        self.assertEqual(self.scan(0).deferred, 1)
        self.assertEqual(self.opt("summary"), "summary queued")
        self.assertEqual(read(self.client), [])
        self.scan()
        frames, = read_during(self.fire, self.client)
        summary, = frames
        self.assertEqual(summary["waiting"], 1)
        self.s.run("set", "-pt", "%0", "@am_record", "broken")
        with patch.object(inventory, "read", return_value=[]):
            stats = self.scan(0)
        self.assertEqual((stats.deferred, stats.stale), (1, 1))
        self.assertEqual(self.scan().stale, 0)
        self.assertEqual(self.s.run("show", "-sqv", "@am_scan_clean"), "0")
        self.assertEqual(self.opt("detail"), "detail queued")
        self.assertEqual(read(self.client), [])
        self.scan()
        frames, = read_during(self.fire, self.client)
        recovered, = frames
        self.assertEqual(recovered["rows"][0]["phase"], "idle")
        self.s.enqueue(Event.REQUEST)
        self.scan()
        frames, = read_during(self.fire, self.client)
        detail, = frames
        self.assertEqual(detail["rows"][0]["phase"], "waiting")

    def test_interrupted_batch_and_bad_records(self) -> None:
        self.scan()
        self.s.agent("codex", "fixture")
        self.s.enqueue(Event.REQUEST)
        with patch.object(Server, "publish", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.scan()
        self.assertEqual(self.s.run("show", "-pqv", "@am_mark"), "W")
        self.assertEqual(self.opt("detail"), "detail queued")
        self.assertEqual(read(self.client), [])
        self.scan()
        frames, = read_during(self.fire, self.client)
        detail, = frames
        self.assertEqual(detail["waiting"], 1)
        self.s.run("set", "-p", "@am_record", "broken")
        self.assertEqual(self.opt("summary"), "summary queued")
        self.assertEqual(read(self.client), [None])
        state = row(0, Phase.IDLE, unread=True).state
        self.s.run("set", "-p", "@am_record", codec.encode(state))
        self.fire()
        self.assertEqual(read(self.client), [])
        self.s.run("set", "-p", "@am_mark", "D")
        self.fire()
        self.assertEqual(read(self.client)[0]["unread"], 1)
        self.assertEqual(self.opt("detail"), "detail")
        self.assertEqual(read(self.client)[0]["unread"], 1)
        self.assertEqual(self.s.run("show", "-pqv", "@am_record"), codec.encode(state))

    def test_malformed_flag_and_rearm(self) -> None:
        self.s.run("set", "-s", "@am_wezterm_enabled", "1:\ny", ";", "set", "-s", "@am_wezterm", "broken")
        with patch.object(wezterm, "publish", side_effect=AssertionError):
            schedule.fire(self.server, "manual", "")
        self.assertTrue(self.s.run("show", "-sqv", "@am_periodic"))
        self.assertTrue(self.s.run("show", "-sqv", "@am_last_scan"))
        with self.assertRaises(TmuxError):
            self.opt("detail")
        self.assertEqual(read(self.client), [])

    def test_reservation_and_worker_restart(self) -> None:
        other = self.s.attach()
        self.scan()
        self.opt("detail")
        self.opt("summary", other)
        first, second = read(self.client)
        self.assertEqual(read(other)[0]["seq"], second["seq"])
        self.assertNotEqual(first["server"], self.server.epoch)
        self.assertEqual(first["server"], second["server"])
        with patch.object(Server, "publish", return_value=None):
            self.fire(1)
        self.assertEqual(read(self.client) + read(other), [])
        original = wezterm.deliver

        def interrupt(server: Server, feed: wezterm.Feed, entry: wezterm.Attachment, frame: bytes) -> int:
            if entry.tty == other.name:
                raise StopIteration
            return original(server, feed, entry, frame)

        with patch.object(wezterm, "deliver", interrupt), self.assertRaises(StopIteration):
            self.fire(1)
        seq = read(self.client)[0]["seq"]
        self.fire()
        self.assertGreater(read(other)[0]["seq"], seq)
        self.assertGreater(read(self.client)[0]["seq"], seq)
        self.opt("off")
        self.opt("off", other)
        self.opt("detail")
        clear, later = read(self.client)
        self.assertIsNone(clear)
        self.assertGreater(later["seq"], seq)
        self.assertEqual(later["server"], first["server"])
        with self.server.writer():
            wezterm.save(self.server, replace(wezterm.load(self.server), seq=wezterm.MAX_SEQ))
        self.fire(1)
        rotated, = read(self.client)
        self.assertNotEqual(rotated["server"], first["server"])
        self.assertEqual(rotated["seq"], 1)

    def test_offset_heartbeat_jitter_and_unsettled_tick(self) -> None:
        self.scan()
        for backend in ("monitor", "poll"):
            interval = schedule.interval(backend)
            period = 10 // interval
            with patch.object(wezterm, "time", wraps=time) as clock:
                clock.time.return_value = 101.1
                self.opt("summary")
                first, = read(self.client)
                self.opt("summary")
                self.fire()
                for tick in range(1, period):
                    clock.time.return_value = 100 + interval * tick
                    self.fire(period)
                self.assertEqual(read(self.client), [])
                clock.time.return_value = 109.8
                self.fire(period)
                self.assertEqual(read(self.client)[0]["seq"], first["seq"] + 1)
                self.s.run("set", "-s", "@am_scan_clean", "0")
                for tick in range(period):
                    clock.time.return_value += interval
                    self.fire(period)
                self.assertEqual(read(self.client), [])
                self.scan()
                self.fire()
                self.fire()
                self.assertEqual(len(read(self.client)), 1)
                self.opt("off")
                self.assertEqual(read(self.client), [None])

    def reattach(self, tty: str, slave: int) -> None:
        self.s.run("detach-client", "-t", tty)
        self.client.proc.wait(timeout=3)
        self.client.proc = subprocess.Popen([*self.s.cmd, "attach"], env=self.s.env,
                                            stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        eventually(lambda: self.s.run("list-clients", "-F", "#{client_name}") == tty)

    def test_client_replaced_while_waiting_for_writer(self) -> None:
        self.scan()
        tty = self.client.name
        slave = os.open(tty, os.O_RDWR | os.O_NOCTTY)
        self.addCleanup(os.close, slave)
        writer = self.server.writer()

        def replacing_writer() -> AbstractContextManager[int]:
            self.reattach(tty, slave)
            return writer

        with patch.object(Server, "writer", side_effect=replacing_writer), self.assertRaises(TmuxError):
            self.opt("detail")
        self.assertEqual(read(self.client), [])
        self.assertFalse(wezterm.load(self.server).clients)

    @unittest.skipUnless(sys.platform == "darwin", "macOS terminal queue")
    def test_busy_terminal_retries_without_a_partial_sequence(self) -> None:
        self.s.run("set", "status", "off")
        self.scan()
        self.client.read()
        fd = os.open(self.client.name, os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
        try:
            self.assertEqual(os.write(fd, b"x" * 900), 900)
            self.assertEqual(self.opt("detail"), "detail queued")
            self.assertNotIn(wezterm.PREFIX, self.client.read())
            self.fire()
            delivered, = read(self.client)
            self.assertEqual(delivered["rows"], [])
            self.assertFalse(wezterm.load(self.server).clients[0].pending)
        finally:
            os.close(fd)

    def test_transient_queue_pressure_rechecks_before_writing(self) -> None:
        self.scan()
        self.client.read()
        for second in (0, wezterm.DARWIN_TTY_CAPACITY):
            queue = [struct.pack("i", n) for n in (wezterm.DARWIN_TTY_CAPACITY, second)]
            with (patch.object(wezterm, "sys", platform="darwin"),
                  patch.object(wezterm.fcntl, "ioctl", side_effect=queue) as check,
                  patch.object(os, "write", wraps=os.write) as write):
                self.assertEqual(self.opt("summary"), "summary queued" if second else "summary")
                self.assertEqual(check.call_count, 2)
                self.assertEqual(write.call_count, int(not second))
            self.assertEqual(wezterm.load(self.server).clients[0].pending, bool(second))
            self.fire()
            self.assertEqual(len(read(self.client)), 1)
            self.opt("off")
            self.assertEqual(read(self.client), [None])

    def test_timeout_around_a_write_keeps_the_client(self) -> None:
        self.scan()
        self.opt("summary")
        self.client.read()
        write_frame = wezterm.write_frame
        for wrote in (True, False):
            def expire(server: Server, reserved: wezterm.Feed, entry: wezterm.Attachment, frame: bytes) -> int:
                written = write_frame(server, reserved, entry, frame) if wrote else 0
                time.sleep(max(0, server.timeout()))
                if not wrote:
                    raise TmuxTimeout("report timeout")
                return written

            with self.subTest(wrote=wrote):
                self.s.run("set", "-s", "@am_wezterm", replace(wezterm.load(self.server), signature="-").token("a" * 24))
                with self.server.writer(), patch.object(wezterm, "write_frame", expire):
                    wezterm.publish(self.server, 0)
                self.assertEqual([a.mode for a in wezterm.load(self.server).clients], ["summary"])
                self.assertEqual(len(read(self.client)), int(wrote))
                self.fire()
                self.assertEqual(len(read(self.client)), 1)

    def test_timeout_does_not_restore_revoked_consent(self) -> None:
        for change in (("set", "-s", "@am_wezterm_enabled", "0"), ("set", "-su", "@am_wezterm")):
            self.opt("summary")
            feed = wezterm.load(self.server)

            def revoke(*_: object) -> int:
                self.s.run(*change)
                raise TmuxTimeout("report timeout")

            with (self.subTest(change=change), self.server.writer(), patch.object(wezterm, "write_frame", revoke),
                  self.assertRaises(TmuxTimeout)):
                wezterm.deliver(self.server, feed, feed.clients[0], b"frame")
            self.assertEqual(wezterm.load(self.server).clients, ())
            self.s.run("set", "-su", "@am_wezterm")

    def test_configure_clear_retries_would_block(self) -> None:
        self.opt("detail")
        self.client.read()
        with (patch.object(wezterm, "sys", platform="linux"),
              patch.object(os, "write", wraps=os.write,
                           side_effect=[BlockingIOError(errno.EAGAIN, "busy"), DEFAULT]) as write,
              patch.object(wezterm, "time") as clock):
            self.assertEqual(self.opt("off"), "off")
            clock.sleep.assert_called_once_with(0.005)
            self.assertEqual(write.call_count, 2)
            self.assertEqual(write.call_args_list[0], write.call_args_list[1])
        self.assertEqual(read(self.client), [None])

    def test_revocation_during_snapshot_retry_survives_next_publish(self) -> None:
        self.scan()
        for change in (("set", "-s", "@am_wezterm_enabled", "0"), ("set", "-su", "@am_wezterm")):
            self.opt("summary")
            with (self.subTest(change=change), patch.object(wezterm, "sys", platform="linux"),
                  patch.object(os, "write", side_effect=BlockingIOError(errno.EAGAIN, "busy")) as write,
                  patch.object(wezterm, "time", wraps=time) as clock):
                clock.sleep.side_effect = lambda delay: self.s.run(*change)
                self.fire(1)
                self.assertFalse(wezterm.load(self.server).clients)
                self.fire(1)
                write.assert_called_once()

    def test_would_block_rechecks_consent_and_attachment(self) -> None:
        tty = self.client.name
        slave = os.open(tty, os.O_RDWR | os.O_NOCTTY)
        self.addCleanup(os.close, slave)
        for change in (lambda: self.s.run("set", "-s", "@am_wezterm_enabled", "0"),
                       lambda: self.s.run("set", "-su", "@am_wezterm"),
                       lambda: self.reattach(tty, slave)):
            self.opt("summary")
            with (patch.object(wezterm, "sys", platform="linux"),
                  patch.object(os, "write", side_effect=BlockingIOError(errno.EAGAIN, "busy")) as write,
                  patch.object(wezterm, "time") as clock):
                clock.sleep.side_effect = lambda delay: change()
                self.assertEqual(self.opt("off"), "off")
                clock.sleep.assert_called_once()
                write.assert_called_once()

    def test_no_retry_for_ambiguous_error_short_write_or_alert(self) -> None:
        self.opt("summary")
        feed = wezterm.load(self.server)
        entry, = feed.clients
        for frame, outcome in ((wezterm.CLEAR, BlockingIOError()), (wezterm.CLEAR, InterruptedError()),
                               (wezterm.CLEAR, OSError(errno.EIO, "error")), (wezterm.CLEAR, 6),
                               (b"\033]9;alert\a", BlockingIOError(errno.EAGAIN, "busy"))):
            with (self.subTest(outcome=outcome), self.server.writer(),
                  patch.object(wezterm, "sys", platform="linux"),
                  patch.object(os, "write", side_effect=[outcome]) as write,
                  patch.object(wezterm, "time") as clock):
                self.assertEqual(wezterm.deliver(self.server, feed, entry, frame),
                                 outcome if isinstance(outcome, int) else 0)
                write.assert_called_once()
                clock.sleep.assert_not_called()

    def test_retry_deadline_and_reservation(self) -> None:
        server = replace(self.server, deadline=wezterm.BUDGET)
        call = Server.call
        for stage in ("low", "sleep", "validation"):
            self.opt("summary")
            feed = wezterm.load(self.server)
            entry, = feed.clients
            with (self.subTest(stage=stage), self.server.writer(), patch("monitor.tmux.time") as clock,
                  patch.object(wezterm, "sys", platform="linux"), patch.object(wezterm, "time") as timer):
                clock.monotonic.return_value = 0

                def blocked(fd: int, data: bytes) -> int:
                    if stage == "low":
                        clock.monotonic.return_value = wezterm.BUDGET - 0.054
                    raise BlockingIOError(errno.EAGAIN, "busy")

                def pause(delay: float) -> None:
                    if stage == "sleep":
                        clock.monotonic.return_value = wezterm.BUDGET

                def validate(instance: Server, *args: str) -> str:
                    result = call(instance, *args)
                    if args[0] == "list-clients" and stage == "validation" and timer.sleep.called:
                        clock.monotonic.return_value = wezterm.BUDGET
                    return result

                timer.sleep.side_effect = pause
                with patch.object(os, "write", side_effect=blocked) as write, patch.object(Server, "call", validate):
                    if stage == "low":
                        self.assertEqual(wezterm.deliver(server, feed, entry, wezterm.CLEAR), 0)
                        timer.sleep.assert_not_called()
                        self.assertEqual(wezterm.load(self.server), feed)
                    else:
                        with self.assertRaisesRegex(TmuxError, "report timeout"):
                            wezterm.deliver(server, feed, entry, wezterm.CLEAR)
                        timer.sleep.assert_called_once()
                        self.assertFalse(wezterm.load(self.server).clients)
                    write.assert_called_once()

    def test_only_blocked_recipient_retries_on_next_scan(self) -> None:
        self.scan()
        other = self.s.attach()
        self.opt("summary")
        read(self.client)
        write = os.write

        def blocked(fd: int, data: bytes) -> int:
            if os.ttyname(fd) == other.name:
                raise BlockingIOError
            return write(fd, data)

        with patch.object(os, "write", blocked):
            self.assertEqual(self.opt("detail", other), "detail queued")
        self.assertEqual(len(read(self.client)), 1)
        self.assertEqual(read(other), [])
        self.assertEqual(self.opt("detail", other), "detail queued")
        self.scan()
        self.fire()
        self.assertEqual(read(self.client), [])
        self.assertIn("rows", read(other)[0])
        self.assertEqual(self.opt("detail", other), "detail")

    def test_interrupted_write_does_not_reuse_consent(self) -> None:
        self.scan()
        write = os.write
        for clear in (False, True):
            self.opt("detail")
            read(self.client)

            def interrupt(fd: int, data: bytes) -> int:
                write(fd, data[:6])
                raise StopIteration

            with patch.object(os, "write", interrupt), self.assertRaises(StopIteration):
                if clear:
                    self.opt("off")
                else:
                    self.fire(1)
            self.assertIn(wezterm.PREFIX[:6], self.client.read())
            self.fire(1)
            self.opt("off")
            self.assertNotIn(wezterm.PREFIX[:6], self.client.read())
            self.assertFalse(wezterm.load(self.server).clients)

    def test_replacement_after_open_and_same_tty_reattach(self) -> None:
        self.scan()
        self.opt("detail")
        self.assertEqual(len(read(self.client)), 1)
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        opened = []
        real_open = os.open
        tty = self.client.name

        def detach(path: str, flags: int, *args: int) -> int:
            fd = real_open(path, flags, *args)
            if path == tty:
                opened.append(fd)
                self.reattach(tty, slave)
            return fd

        slave = os.open(tty, os.O_RDWR | os.O_NOCTTY)
        self.addCleanup(os.close, slave)
        with patch.object(os, "open", detach), patch.object(os, "write", side_effect=AssertionError):
            self.fire(1)
        fd, = opened
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.fire(1)
        self.assertEqual(read(self.client), [])
        self.assertFalse(wezterm.load(self.server).clients)
        self.opt("summary")
        self.assertFalse(wezterm.load(self.server).clients[0].alerts)
        self.assertEqual(self.s.run("show", "-sqv", "@agent-monitor-alert-owner"), "monitor")

    def test_loss_and_revocation(self) -> None:
        self.scan()
        other = self.s.attach()
        self.opt("detail")
        self.opt("summary", other)
        read(self.client)
        read(other)
        original = os.write

        def short(fd: int, data: bytes) -> int:
            return original(fd, data[:6] if os.ttyname(fd) == self.client.name else data)

        with patch.object(os, "write", short):
            self.fire(1)
        self.assertIn(wezterm.PREFIX[:6], self.client.read())
        self.assertEqual(len(read(other)), 1)
        self.fire(1)
        self.assertEqual(self.opt("off"), "off")
        self.assertNotIn(wezterm.PREFIX[:6], self.client.read())
        self.opt("detail")
        self.assertEqual(len(read(self.client)), 1)
        with patch.object(os, "write", side_effect=BlockingIOError):
            self.assertEqual(self.opt("off"), "off")
        self.assertEqual([c.tty for c in wezterm.load(self.server).clients], [other.name])
        self.opt("detail")
        with patch.object(os, "write", short), self.assertRaises(TmuxError):
            self.opt("summary")
        self.assertEqual([c.tty for c in wezterm.load(self.server).clients], [other.name])

    def test_control_refused(self) -> None:
        with subprocess.Popen([*self.s.cmd, "-C", "attach"], env=self.s.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as control:
            try:
                def name() -> str:
                    return self.s.run("list-clients", "-f", "#{client_control_mode}", "-F", "#{client_name}")

                control_name = eventually(name)
                with self.assertRaises(TmuxError):
                    wezterm.configure(self.server, "summary", control_name)
            finally:
                control.terminate()
                control.communicate(timeout=3)
        self.assertEqual(read(self.client), [])

    def test_installed_cli_hidden_wait_navigation_reload_disable(self) -> None:
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "fixture", "%1")
        other = self.s.attach()
        self.s.cli("install")
        self.s.wait_for_bootstrap()
        self.s.enqueue(Event.REQUEST, "%1", wake=True)
        eventually(lambda: self.s.run("show", "-pqv", "-t", "%1", "@am_mark") == "W")
        self.assertEqual(read(self.client) + read(other), [])

        def subscribe(mode: str, client: Terminal) -> None:
            self.assertEqual(self.s.cli("wezterm", mode, "--client", client.name), mode)

        first, second = read_during(lambda: subscribe("summary", self.client), self.client, other)
        self.assertEqual(first[0]["waiting"], 1)
        self.assertEqual(second, [])
        (summary,), (detail,) = read_during(lambda: subscribe("detail", other), self.client, other)
        self.assertNotIn("rows", summary)
        self.assertEqual(detail["rows"][0]["phase"], "waiting")
        self.assertEqual(summary, {k: detail[k] for k in summary})
        busy = self.s.run("new-window", "-P", "-F", "#{pane_id}",
                          "i=0; while [ $i -lt 500 ]; do printf 'busy %080d\\n' $i; "
                          "i=$((i+1)); sleep 0.01; done; sleep 600")
        self.s.capture_until(busy, "busy")
        self.server = Server.connect(self.s.socket)
        for frames in read_during(lambda: self.fire(1), self.client, other):
            self.assertEqual(frames[0]["waiting"], 1)
        self.s.cli("alerts", "on", "--confirm-hooks", "--client", self.client.name)
        for frames in read_during(lambda: self.s.cli("install"), self.client, other):
            self.assertEqual(frames, [None])
        eventually(lambda: self.s.run("show", "-sqv", "@am_scan_clean") == "1")

        self.assertFalse(self.s.run("show", "-sqv", "@am_alerts"))
        self.assertEqual(self.s.run("show", "-sqv", "@agent-monitor-alert-owner"), "monitor")

        def reenable_then_disable() -> None:
            self.s.cli("wezterm", "detail", "--client", other.name)
            self.s.cli("disable")

        first, second = read_during(reenable_then_disable, self.client, other)
        self.assertIsNone(second[-1])
        self.assertEqual(first, [])
        self.assertNotRegex(self.s.run("show", "-s"), "@am_(wezterm|scan_clean)")

    def test_disabled_metadata_only_event_needs_no_summary_call(self) -> None:
        self.scan()
        self.s.run("set", "-p", "@am_label", "stale")
        with self.server.writer(), patch.object(Server, "publish", autospec=True) as commit:
            scan.reconcile(self.server, "event")
            commit.assert_called_once_with(self.server)
        self.assertEqual(self.s.run("show", "-sqv", "@am_scan_clean"), "1")
        self.assertFalse(self.s.run("show", "-pqv", "@am_label"))

    def test_recovered_worker_consumes_periodic_heartbeat(self) -> None:
        self.scan()
        self.opt("summary")
        first, = read(self.client)
        self.s.run("set", "-s", "@am_backend", "monitor", ";", "set", "-s", "@am_queued", "periodic")
        with patch.object(schedule, "arm"), patch.object(schedule, "watch"):
            schedule.fire(self.server, "bootstrap", "")
        self.assertEqual(read(self.client)[0]["seq"], first["seq"] + 1)
