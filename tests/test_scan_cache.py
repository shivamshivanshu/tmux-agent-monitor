from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

from monitor import codec, inventory, scan
from monitor.model import PaneRef
from monitor.tmux import Server, TmuxError
from tests.support import WAIT, WORK, TmuxTest, eventually


class ScanCacheTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        self.frame = self.s.agent("codex", WORK)
        self.s.run("set", "-s", "@am_epoch", "a" * 24)
        self.server = Server.connect(self.s.socket)
        self.cache: scan.GenerationCache = {}
        self.reconcile("manual")
        self.initial = self.ref()
        if self.initial.generation is None:
            self.skipTest("tmux lacks pane output generations")
        self.redraw(WORK.replace("1s", "2s"))

    def reconcile(self, trigger: str = "event") -> scan.ScanStats:
        with self.server.writer():
            return scan.reconcile(self.server, trigger, cache=self.cache)

    def ref(self) -> PaneRef:
        ref, = inventory.read(self.server)
        return ref

    def redraw(self, screen: str) -> None:
        self.frame.write_text(screen)
        eventually(lambda: self.s.run("capture-pane", "-p").startswith(screen))

    def test_streaming_then_wait(self) -> None:
        self.assertNotEqual(self.initial.generation, self.ref().generation)
        self.assertEqual(self.reconcile().captures, 1)
        self.assertEqual(self.ref().record, self.initial.record)
        self.assertEqual(self.reconcile().captures, 0)
        self.redraw(WORK.replace("1s", "3s"))
        self.s.run("set", "-p", "@am_mark", "W", ";", "set", "-p", "@am_ignore", "1",
                   ";", "set", "-p", "@am_label", "stale")
        self.assertEqual(self.reconcile().captures, 1)
        ref = self.ref()
        self.assertEqual((ref.record, ref.mark, ref.ignored, ref.label), (self.initial.record, "R", False, ""))
        self.redraw(WAIT)
        self.assertEqual(self.reconcile().captures, 1)
        self.assertEqual(self.ref().mark, "W")
        self.assertNotEqual(self.ref().record, self.initial.record)

    def test_record_change_with_the_same_mark(self) -> None:
        self.reconcile()
        working = codec.decode(self.initial.record)
        token = codec.encode(replace(working, rule="stale"))
        self.s.run("set", "-p", "@am_record", token)
        self.assertEqual(self.reconcile().captures, 1)
        ref = self.ref()
        self.assertEqual(codec.decode(ref.record), replace(working, generation=ref.generation))

    def test_inbox_forces_capture_and_publication(self) -> None:
        self.reconcile()
        self.s.run("set", "-p", "@am_inbox", "stale")
        self.assertEqual(self.reconcile().captures, 1)
        ref = self.ref()
        self.assertFalse(ref.inbox)
        self.assertEqual(codec.decode(ref.record).generation, ref.generation)

    def test_restart_and_full_scan(self) -> None:
        self.assertEqual(self.reconcile().captures, 1)
        self.cache = {}
        self.assertEqual(self.reconcile().captures, 1)
        self.assertEqual(self.reconcile("periodic").captures, 1)
        ref = self.ref()
        self.assertEqual(codec.decode(ref.record).generation, ref.generation)
        self.assertEqual(self.reconcile().captures, 0)

    def test_resize_and_replacement(self) -> None:
        self.reconcile()
        self.s.run("resize-window", "-x", "100")
        self.assertEqual(self.reconcile().captures, 1)
        self.assertEqual(codec.decode(self.ref().record).width, 100)
        self.redraw(WORK.replace("1s", "3s"))
        self.reconcile()
        self.s.agent("codex", WAIT)
        self.assertEqual(self.reconcile().captures, 1)
        self.assertEqual(self.ref().mark, "W")

    def test_failed_reconcile_retries_same_generation(self) -> None:
        changed = self.ref()
        self.s.run("set", "-p", "@am_label", "stale")
        with patch.object(inventory, "read", side_effect=TmuxError("unavailable")), self.assertRaises(TmuxError):
            self.reconcile()
        with patch.object(inventory, "read", return_value=[]):
            stats = self.reconcile()
        self.assertEqual((stats.captures, stats.stale), (1, 1))
        self.assertEqual(self.ref().generation, changed.generation)
        self.assertEqual(self.reconcile().captures, 1)
        self.assertEqual(self.reconcile().captures, 0)
