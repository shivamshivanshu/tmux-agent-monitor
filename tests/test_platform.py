from __future__ import annotations

from tests.support import TmuxTest, eventually


class PlatformTest(TmuxTest):
    def test_versions_and_monitor_capability(self) -> None:
        version, generation = self.s.run("display", "-p", "#{version}:#{pane_output_generation}").split(":")
        self.assertRegex(version, r"^3\.(?:[7-9]|\d{2})")
        self.assertEqual(generation.isdigit(), "-B" in self.s.run("list-commands", "set-hook"))

    def test_pty_and_live_capture_during_copy(self) -> None:
        frame = self.s.agent("codex", "first line")
        client = self.s.attach()
        self.assertEqual(self.s.run("list-clients", "-F", "#{client_name}"), client.name)
        self.s.run("copy-mode", "-t", "%0")
        frame.write_text("new frame")
        eventually(lambda: "new frame" in self.s.run("capture-pane", "-pt", "%0"))
        self.assertIn("first line", self.s.run("capture-pane", "-pMt", "%0"))
