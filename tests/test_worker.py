from __future__ import annotations

import os
import signal
import subprocess
import time
from unittest.mock import patch

from monitor import scan, schedule
from monitor.tmux import Server
from tests.support import TmuxTest, eventually


def processes() -> dict[int, tuple[int, str]]:
    lines = subprocess.run(["ps", "-ww", "-U", str(os.getuid()), "-o", "pid=,ppid=,stat=,command="], check=True,
                           capture_output=True, text=True, errors="replace", timeout=3).stdout
    result = {}
    for line in lines.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and "Z" not in parts[2]:
            result[int(parts[0])] = int(parts[1]), parts[3]
    return result


class WorkerTest(TmuxTest):
    def option(self, key: str) -> str:
        return self.s.run("show", "-sqv", "@am_" + key)

    def install(self) -> tuple[Server, int, int]:
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        eventually(lambda: self.option("last_scan") and not self.option("follow"))
        worker = int(self.option("worker"))

        def waiters() -> list[int]:
            return [pid for pid, (parent, command) in processes().items()
                    if parent == worker and f"wait-for am-{server.epoch}" in command]

        eventually(waiters)
        waiter, = waiters()
        return server, worker, waiter

    def kill_worker(self, server: Server, pid: int) -> None:
        self.assertIn(f"--server {server.pid} --epoch {server.epoch} worker", processes()[pid][1])
        os.kill(pid, signal.SIGKILL)

    def expect_recovery(self, stamp: str, start: float) -> None:
        limit = schedule.interval(self.option("backend")) + 2
        eventually(lambda: self.option("last_scan") != stamp and not self.option("queued"), limit)
        self.assertLess(time.monotonic() - start, limit)

    def test_death_while_waiting_with_stale_queue(self) -> None:
        server, worker, waiter = self.install()
        stamp = self.option("last_scan")
        self.s.run("set", "-s", "@am_queued", "1")
        start = time.monotonic()
        self.kill_worker(server, worker)
        self.expect_recovery(stamp, start)
        self.assertNotEqual(str(worker), self.option("worker"))
        eventually(lambda: waiter not in processes())

    def test_lost_wake_with_live_worker(self) -> None:
        server, worker, _ = self.install()
        stamp = self.option("last_scan")
        start = time.monotonic()
        self.s.run("set", "-s", "@am_queued", "1")
        self.expect_recovery(stamp, start)
        self.assertEqual(str(worker), self.option("worker"))
        with self.assertRaises(BlockingIOError), server.worker():
            self.fail()

    def test_periodic_and_retry_killed_before_rearm(self) -> None:
        server, worker, _ = self.install()
        stamp = self.option("last_scan")
        with server.writer():
            schedule.arm(server, "periodic", 1)
            eventually(lambda: self.option("queued") == "periodic")
            self.s.run("set", "-su", "@am_queued")
            start = time.monotonic()
            self.kill_worker(server, worker)
            eventually(lambda: self.option("worker") != str(worker))
            self.assertEqual("periodic", self.option("queued"))
            self.kill_worker(server, int(self.option("worker")))
        self.expect_recovery(stamp, start)

    def test_event_during_scan_survives_until_next_wait(self) -> None:
        self.s.run("set", "-s", "@am_epoch", "b" * 24, ";", "set", "-s", "@am_backend", "poll")
        server = Server.connect(self.s.socket)
        schedule.arm(server, "periodic", 2)
        triggers = []

        def reconcile(server: Server, trigger: str, **kwargs: object) -> scan.ScanStats:
            triggers.append(trigger)
            if len(triggers) == 2:
                self.assertTrue(self.option("follow"))
                raise StopIteration
            server.publish(schedule.dispatch(server))
            return scan.ScanStats()

        with patch.object(scan, "reconcile", reconcile), self.assertRaises(StopIteration):
            schedule.worker(server)
        self.assertEqual(["bootstrap", "event"], triggers)

    def test_empty_persistent_server_rearms_and_reuses_worker(self) -> None:
        self.s.run("set", "-s", "exit-empty", "off")
        server, worker, _ = self.install()
        with server.writer():
            schedule.arm(server, "periodic", 1)
            ticket = self.option("periodic")
            self.s.run("kill-session")
        eventually(lambda: self.option("periodic") != ticket)
        self.assertFalse(server.call(*schedule.SESSIONS))
        self.s.run("new-session", "-d", "-s", "return", "sleep 600")
        eventually(lambda: self.s.run("show", "-pqv", "@am_ignore") == "1")
        self.assertEqual(self.option("worker"), str(worker))
        if self.option("backend") == "monitor":
            self.assertIn("1/1 session monitors", self.s.cli("doctor"))

    def test_reload_disable_and_last_session_exit(self) -> None:
        old, worker, waiter = self.install()
        current, replacement, current_waiter = self.install()
        eventually(lambda: {worker, waiter}.isdisjoint(processes()))
        self.s.cli("--server", str(old.pid), "--epoch", old.epoch, "worker")
        self.assertEqual(str(replacement), self.option("worker"))
        self.assertFalse(self.s.run("list-clients"))
        self.s.cli("disable")
        eventually(lambda: {replacement, current_waiter}.isdisjoint(processes()))
        _, worker, waiter = self.install()
        self.s.run("kill-session")
        eventually(lambda: {worker, waiter, current.pid}.isdisjoint(processes()))
