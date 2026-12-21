from __future__ import annotations

from monitor.render import FORMATS, LEGACY
from tests.support import CLAUDE, WORK, TmuxTest, eventually


class StatusTest(TmuxTest):
    def test_rollup_and_restore(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.s.agent("claude", CLAUDE, "%1")
        self.s.agent("codex", WORK)
        self.s.run("new-session", "-ds", "other", "sleep 600")
        self.s.run("link-window", "-s", "@0", "-t", "other:8")
        right = "#(true) %H:%M"
        self.s.run("set", "-g", "status-right", right)
        for name in FORMATS:
            self.s.run("set", "-gw", name, "#I:#W" + LEGACY)
        self.s.run("set", "-wt", "@0", "@claude_state", "busy")
        self.s.cli("install")
        self.s.attach()
        eventually(lambda: self.s.run("display", "-p", "#{@am_W} #{@am_R}") == "1 1")
        for name in FORMATS:
            self.assertIn("#fb4934", self.s.run("display", "-pt", "%0", "#{E:" + name + "}"))
        self.assertIn("W1", self.s.run("display", "-p", "#{E:status-right}"))
        self.assertTrue(self.s.run("show", "-gv", "status-right").endswith(right))
        self.s.cli("disable")
        self.assertEqual(self.s.run("show", "-gv", "status-right"), right)
        for name in FORMATS:
            self.assertEqual(self.s.run("show", "-gwv", name), "#I:#W" + LEGACY)
        self.assertEqual(self.s.run("show", "-wvt", "@0", "@claude_state"), "busy")
