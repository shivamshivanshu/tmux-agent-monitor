from __future__ import annotations

import subprocess

from monitor import inventory, labels
from monitor.picker import Picker
from monitor.tmux import Server
from tests.support import IDLE, TmuxTest, eventually


class LabelTest(TmuxTest):
    def test_literal_and_reload_reset(self) -> None:
        self.s.agent("codex", IDLE)
        self.s.cli("install")
        c = self.s.attach()
        eventually(lambda: self.s.run("display", "-p", "#{@am_record}"))
        text = "x; #{pane_id} #(touch BAD) $HOME"
        for value in (text, ""):
            c.send(b"\x02N")
            eventually(lambda: "@am_picker_" in self.s.run("show", "-s"))
            c.send(value.encode() + b"\r")
            eventually(lambda: "@am_picker_" not in self.s.run("show", "-s"))
            self.s.cli("install")
            token = self.s.run("display", "-p", "#{@am_label}")
            self.assertEqual(bool(token), bool(value))
            self.assertNotIn(text, self.s.cli("list", "--json"))
            if value:
                self.assertIn(value, c.read(0.1).decode(errors="replace") + self.open_list(c))
        self.assertFalse((self.s.home / "BAD").exists())
        self.assertEqual(labels.clip("界" * 28, 48), "界" * 24)
        self.assertEqual(labels.ellipsize("a\u0301界bc", 4), "a\u0301界…")
        self.assertEqual(labels.ellipsize("a\u0301界bc", 5), "a\u0301界bc")

    def open_list(self, client) -> str:
        client.send(b"\x02G")
        eventually(lambda: "@am_picker_" in self.s.run("show", "-s"))
        screen = client.read(0.4)
        client.send(b"q")
        eventually(lambda: "@am_picker_" not in self.s.run("show", "-s"))
        return screen.decode(errors="replace")

    def test_session_selects_first_arrival_and_refreshes_renamed_group(self) -> None:
        self.s.cli("install")
        self.s.attach()
        server = Server.connect(self.s.socket)
        picker = Picker(server, inventory.clients(server)[0], "session")
        picker.key("\t")
        picker.refresh()
        self.assertFalse(picker.items)
        self.s.agent("codex", IDLE)
        self.s.cli("scan")
        picker.refresh()
        self.assertTrue(picker.selected.name.startswith("first"))
        self.s.run("rename-session", "renamed")
        picker.refresh()
        self.assertTrue(picker.selected.name.startswith("first"))
        picker.labels.expires = 0
        picker.refresh()
        self.assertTrue(picker.selected.name.startswith("renamed"))

    def test_project_outside_git_on_branch_and_detached(self) -> None:
        def git(*args: str) -> str:
            return subprocess.run(["git", *args], cwd=self.s.home, env=self.s.env,
                                  check=True, text=True, stdout=subprocess.PIPE).stdout.strip()

        path = str(self.s.home)
        self.assertEqual(labels.project(path), "")
        git("init", "-q", "--template=", "-b", "topic")
        self.assertEqual(labels.project(path), f"{self.s.home.name} topic")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-q", "--allow-empty", "-m", "Fixture")
        git("checkout", "--detach", "-q")
        self.assertEqual(labels.project(path), f"{self.s.home.name} {git('rev-parse', '--short', 'HEAD')}")
