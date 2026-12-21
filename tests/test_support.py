from __future__ import annotations

import os
from unittest.mock import patch

from tests.support import TmuxTest


class TerminalTest(TmuxTest):
    def test_split_marker_is_consumed_only_once(self) -> None:
        client = self.s.attach()
        self.s.run("respawn-pane", "-k", "printf split-marker; exec sleep 600")
        read = os.read
        with patch.object(os, "read", lambda fd, size: read(fd, min(size, 3))):
            self.assertIn(b"split-marker", client.read_until(b"split-marker"))
        with self.assertRaisesRegex(AssertionError, "split-marker"):
            client.read_until(b"split-marker", timeout=0)
