from monitor import install
from monitor.install import LEGACY_STRIP, LEGACY_SUMMARY
from monitor.model import Event
from monitor.tmux import Server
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
                   ";", "set", "-g", RIGHT, "#(true) %H:%M",
                   ";", "set", "-g", "@agent-monitor-style", "all",
                   ";", "set", "-g", "@agent-monitor-summary", "on")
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
            self.assertEqual(install.manifest(Server.connect(self.s.socket))["formats"], {})
            for mark in "WDR":
                self.assertFalse(self.s.run("show", "-sqv", "@am_" + mark))
        self.s.cli("disable")
        self.assertEqual(self.theme(), original)

    def legacy(self, current: dict[str, str], recorded: dict[str, str] | None = None) -> None:
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        data = install.manifest(server)
        before = {WINDOW: "#I" + CLAUDE_SUFFIX, CURRENT: "#W" + CLAUDE_SUFFIX, RIGHT: "%H:%M"}
        after = recorded or {WINDOW: "#I " + LEGACY_STRIP, CURRENT: "#W " + LEGACY_STRIP,
                             RIGHT: LEGACY_SUMMARY + "%H:%M"}
        data["formats"] = {name: [before[name], after[name]] for name in after}
        install.save(server, data)
        for name, value in current.items():
            self.s.run("set", "-g" if name == RIGHT else "-gw", name, value)

    def test_upgrade_restores_exact_and_preserves_edited_formats(self) -> None:
        self.legacy({WINDOW: "#I " + LEGACY_STRIP, CURRENT: "#[bg=#458588] #W*  " + LEGACY_STRIP,
                     RIGHT: LEGACY_SUMMARY + "  %H "})
        for mark in "WDR":
            self.s.run("set", "-s", "@am_" + mark, "1")
        self.s.cli("install")
        self.assertEqual(self.theme(), {WINDOW: "#I" + CLAUDE_SUFFIX, CURRENT: "#[bg=#458588] #W*  ",
                                        RIGHT: "  %H "})
        for mark in "WDR":
            self.assertFalse(self.s.run("show", "-sqv", "@am_" + mark))

    def test_disable_preserves_ambiguous_moved_or_replaced_formats(self) -> None:
        current = {WINDOW: "mine" + LEGACY_STRIP * 2, CURRENT: LEGACY_STRIP + " moved", RIGHT: "clock"}
        self.legacy(current)
        self.s.cli("disable")
        self.assertEqual(self.theme(), current)

    def test_disable_requires_matching_recorded_decoration(self) -> None:
        current = {WINDOW: "mine" + LEGACY_STRIP, CURRENT: "edited" + LEGACY_STRIP, RIGHT: LEGACY_SUMMARY + "clock"}
        self.legacy(current, {WINDOW: "mine", CURRENT: LEGACY_STRIP * 2, RIGHT: "old"})
        self.s.cli("disable")
        self.assertEqual(self.theme(), current)
