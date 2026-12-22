import json
import shlex
import shutil
import unittest
from pathlib import Path

from monitor.model import Event
from tests.support import ROOT, Scratch, TmuxTest, eventually


class ColdStartTest(unittest.TestCase):
    @unittest.skipUnless((Path.home() / ".tmux/plugins/tpm/tpm").is_file(), "local TPM absent")
    def test_offline_tpm(self) -> None:
        s = Scratch(socket_name="private")
        self.addCleanup(s.close)
        s.env["TMUX_TMPDIR"] = str(s.home)
        config = s.home / ".config/tmux/tmux.conf"
        plugins = config.parent / "plugins"
        plugins.mkdir(parents=True)
        (plugins / "tmux-agent-monitor").symlink_to(ROOT)
        (plugins / "tpm").symlink_to(Path.home() / ".tmux/plugins/tpm")
        quickstart = (ROOT / "INSTALL.md").read_text().split("```tmux\n", 1)[1].split("```", 1)[0]
        config.write_text("set -g prefix C-a\n" + quickstart +
                          "run-shell '~/.config/tmux/plugins/tpm/tpm'\n")
        s.start(config=str(config))
        eventually(lambda: s.run("show", "-sqv", "@am_last_scan"))
        s.agent("codex", "fixture")
        s.enqueue(Event.REQUEST, wake=True)
        eventually(lambda: s.run("display", "-p", "#{@am_mark}") == "W")
        self.assertEqual(s.run("show", "-gv", "prefix"), "C-a")
        client = s.attach()
        eventually(lambda: s.run("display", "-p", "#{window_panes}") == "2")
        self.assertEqual(s.run("display", "-p", "#{pane_id}"), "%0")
        self.assertEqual(s.run("display", "-p", "-t", "%1", "#{pane_width}:#{pane_at_right}"), "34:1")
        s.capture_until("%1", "WAIT")
        client.send(b"\x01B")
        eventually(lambda: s.run("display", "-p", "#{window_panes}") == "1")
        s.run("source-file", str(config))
        s.cli("scan")
        self.assertEqual(s.run("display", "-p", "#{window_panes}"), "1")
        client.send(b"\x01B")
        eventually(lambda: s.run("display", "-p", "#{window_panes}") == "2")
        self.assertFalse((s.home / ".codex").exists())
        self.assertFalse((s.home / ".claude").exists())
        s.cli("disable")


class IntegrationTest(TmuxTest):
    def test_plugin_path_and_session_redaction(self) -> None:
        clone = self.s.home / "repo, name's"
        for directory in ("monitor", "bin"):
            shutil.copytree(ROOT / directory, clone / directory)
        self.s.run("rename-session", "-t", "$0", "secret #($HOME)")
        self.s.agent("codex", "Working in private")
        self.s.run("run-shell", shlex.quote(str(clone / "bin/agent-monitor")) + " install")
        self.s.enqueue(Event.PROMPT, wake=True)
        eventually(lambda: self.s.run("display", "-p", "#{@am_mark}") == "R")
        raw = self.s.cli("list", "--json")
        self.assertNotIn("secret", raw)
        self.assertNotIn("Working", raw)
        self.assertEqual(json.loads(raw)["version"], 1)
        self.s.cli("disable")

    def test_copied_theme_and_legacy_hook(self) -> None:
        config = self.s.home / "theme.conf"
        config.write_text(
            "set -g @agent-monitor-style auto\n"
            "set -g prefix C-a\nset -g focus-events on\nset -g status-right-length 40\n"
            "set -g status-right '#[fg=#689d6a]#[bg=#689d6a,fg=#282828,bold]  %H:%M  '\n"
            "setw -g window-status-format '#[fg=#a89984,bg=#3c3836,nobold] #I:#W#{?#{@claude_state}, #[default]  , }'\n"
            "setw -g window-status-current-format '#[fg=#282828,bg=#458588,bold] #I:#W*#{?#{@claude_state}, #[default]  , }'\n"
        )
        self.s.run("source-file", str(config))
        base = self.s.run("show", "-gwv", "window-status-current-format")
        self.s.agent("codex", "fixture")
        for _ in range(2):
            self.s.run("source-file", str(config))
            self.s.cli("install")
            self.s.enqueue(Event.REQUEST, wake=True)
            self.s.run("set", "-w", "@claude_state", "busy")
            eventually(lambda: self.s.run("display", "-p", "#{@am_mark}") == "W")
            fmt = self.s.run("display", "-p", "#{E:window-status-current-format}")
            self.assertIn("bg=#458588", fmt)
            self.assertNotIn("fb4934", fmt)
            self.assertEqual(self.s.run("show", "-gwv", "window-status-current-format"), base)
        self.s.cli("disable")
        self.assertEqual(self.s.run("show", "-gwv", "window-status-current-format"), base)
        self.assertEqual(self.s.run("show", "-wv", "@claude_state"), "busy")
