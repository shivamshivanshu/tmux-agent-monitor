from monitor.model import Event
from tests.support import TmuxTest, eventually

WINDOW = "window-status-format"
CURRENT = "window-status-current-format"
RIGHT = "status-right"
CLAUDE_SUFFIX = "#{?#{@claude_state}, #[default]  , }"


class StatusTest(TmuxTest):
    def theme(self) -> dict[str, str]:
        return {name: self.s.run("show", "-gv" if name == RIGHT else "-gwv", name)
                for name in (WINDOW, CURRENT, RIGHT)}

    def test_panel_shows_both_agents_and_leaves_theme_intact(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.s.agent("claude", "fixture", "%1")
        self.s.agent("codex", "fixture")
        self.s.run("set", "-gw", CURRENT, "#[bg=#458588] #I:#W* ",
                   ";", "set", "-gw", WINDOW, "#I:#W" + CLAUDE_SUFFIX,
                   ";", "set", "-g", RIGHT, "#(true) %H:%M")
        original = self.theme()
        self.s.attach()
        for reload in (False, True):
            self.s.cli("install")
            if not reload:
                self.s.enqueue(Event.NOTIFY, "%1")
                self.s.enqueue(Event.PROMPT, wake=True)
            side = eventually(self.s.panel)
            rows = self.s.capture_until(side, "WAIT", "RUN").splitlines()
            self.assertEqual(len([row for row in rows if "WAIT" in row or "RUN" in row]), 2)
            self.assertEqual(self.theme(), original)
        self.s.cli("disable")
        self.assertEqual(self.theme(), original)
