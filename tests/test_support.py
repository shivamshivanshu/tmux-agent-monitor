from __future__ import annotations

import os
import shlex
import subprocess
from unittest.mock import patch

from tests.support import TmuxTest, eventually


class ScratchTest(TmuxTest):
    def test_reuse_socket_while_server_drains_a_job(self) -> None:
        client = self.s.attach()
        started = self.s.home / "started"
        job = f"touch {shlex.quote(str(started))} && sleep 0.4"
        with subprocess.Popen([*self.s.cmd, "run-shell", job], env=self.s.env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
            eventually(started.exists)
            self.s.stop()
            self.assertIsNotNone(client.proc.poll())
            self.s.start()
        self.assertEqual(self.s.run("display", "-p", "#{session_name}"), "first")


class TerminalTest(TmuxTest):
    def test_split_marker_is_consumed_only_once(self) -> None:
        client = self.s.attach()
        self.s.run("respawn-pane", "-k", "printf split-marker; exec sleep 600")
        read = os.read
        with patch.object(os, "read", lambda fd, size: read(fd, min(size, 3))):
            self.assertIn(b"split-marker", client.read_until(b"split-marker"))
        with self.assertRaisesRegex(AssertionError, "split-marker"):
            client.read_until(b"split-marker", timeout=0)
