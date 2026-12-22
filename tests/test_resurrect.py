import os
import subprocess
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

from monitor import inventory, resurrect, sidebar
from monitor.model import Event
from monitor.tmux import Server, TmuxError
from tests.support import Scratch, Terminal, eventually

PLUGIN = os.environ.get("AM_RESURRECT_PLUGIN")
CONTINUUM = os.environ.get("AM_CONTINUUM_PLUGIN")
GEOMETRY = "#{pane_index}:#{pane_left}:#{pane_top}:#{pane_width}:#{pane_height}:#{pane_active}"


class SaveTest(unittest.TestCase):
    def scratch(self) -> Scratch:
        # Upstream scripts parse the socket up to the first comma.
        s = Scratch(socket_name="sock")
        s.env["COPYFILE_DISABLE"] = "1"
        self.addCleanup(s.close)
        s.start()
        s.env["TMUX"] = f"{s.socket},{s.run('display', '-p', '#{pid}')},0"
        s.run("set", "-g", "@agent-monitor-side-start", "off",
              ";", "set", "-g", "@agent-monitor-resurrect", "on",
              ";", "set", "-g", "@resurrect-dir", str(s.home / "saved"),
              ";", "set", "-g", "@resurrect-capture-pane-contents", "on",
              ";", "set", "-g", "@resurrect-processes", "false",
              ";", "set", "-g", "default-command", "sleep 600")
        return s

    def fake(self, command: str = "exit 0") -> tuple[Scratch, Path]:
        s = self.scratch()
        script = s.home / "plugin path's" / "tmux-resurrect/scripts/save.sh"
        script.parent.mkdir(parents=True)
        script.write_text('#!/bin/sh\necho "$1" > "$HOME/started"\n' + command + '\n')
        script.chmod(0o700)
        s.run("set", "-g", resurrect.OPTION, str(script), ";", "bind", "C-s", "run-shell", str(script))
        return s, script

    def panel(self, s: Scratch, session: str = "$0", previous: str = "") -> str:
        def current() -> str:
            side = sidebar.Launch.parse(session, s.run("show", "-sqv", sidebar.option(session)))
            return side.pane if side and side.pane != previous else ""

        pane = eventually(current, 12)
        s.capture_until(pane, "Agents")
        return pane

    def open(self, s: Scratch) -> tuple[Terminal, str]:
        s.cli("install")
        client = s.attach()
        client.send(b"\x02B")
        return client, self.panel(s)

    @unittest.skipIf(PLUGIN is None, "set AM_RESURRECT_PLUGIN for real save/restore")
    def test_manual_save_and_restore(self) -> None:
        for edge in ("left", "right"):
            with self.subTest(edge=edge):
                self.round_trip(edge, manual=True)

    @unittest.skipIf(PLUGIN is None or CONTINUUM is None, "set both save plugin paths for continuum")
    def test_continuum_save_and_restore(self) -> None:
        for edge in ("left", "right"):
            with self.subTest(edge=edge):
                self.round_trip(edge, manual=False)

    def round_trip(self, edge: str, *, manual: bool) -> None:
        assert PLUGIN is not None
        s = self.scratch()
        s.run("set", "-g", "@agent-monitor-side-position", edge)
        subprocess.run([Path(PLUGIN) / "resurrect.tmux"], env=s.env, check=True, timeout=8)
        client = s.attach()
        for index, args in enumerate((("respawn-pane", "-k"), ("split-window", "-dh", "-l", "44"),
                                      ("split-window", "-dvt", "%1", "-l", "12"), ("new", "-ds", "other"))):
            s.run(*args, f"echo work-{index}; seq 1 60; exec sleep 600")
        eventually(lambda: all(f"work-{i}" in s.run("capture-pane", "-pS-", "-t", f"%{i}") for i in range(4)))
        other = s.attach("other")
        original = s.run("list-panes", "-t", "first:0", "-F", GEOMETRY)
        s.cli("install")
        self.assertIn("save protection active", s.cli("doctor"))
        client.send(b"\x02B")
        other.send(b"\x02B")
        first, second = self.panel(s), self.panel(s, "$1")
        if not manual:
            s.run("resize-pane", "-t", "%0", "-x", "28")
        s.run("select-pane", "-t", first)
        if manual:
            client.send(b"\x02\x13")
        else:
            assert CONTINUUM is not None
            subprocess.run([Path(CONTINUUM) / "scripts/continuum_save.sh"], env=s.env, check=True, timeout=8)
        replacement = self.panel(s, previous=first)
        self.panel(s, "$1", second)
        self.assertEqual(s.run("display", "-pt", "first:0", "#{pane_id}"), replacement)
        directory = s.home / "saved"
        text = (directory / "last").read_text()
        rows = [line.split("\t") for line in text.splitlines() if line.startswith("pane\t")]
        self.assertEqual([row[9] for row in rows], ["sleep"] * 4)
        self.assertTrue(all("agent-monitor" not in row[10] for row in rows))
        with tarfile.open(directory / "pane_contents.tar.gz") as archive:
            files = [m for m in archive if m.isfile()]
            self.assertEqual(len(files), 4)
            for member in files:
                self.assertNotIn(b"Agents", archive.extractfile(member).read())

        s.cli("disable")
        expected = s.run("list-panes", "-t", "first:0", "-F", GEOMETRY)
        if manual:
            self.assertEqual(expected, original)
        else:
            self.assertNotEqual(expected, original)
        restored = self.scratch()
        restored.attach()
        restored.run("set", "-g", "@resurrect-dir", str(directory))
        subprocess.run([Path(PLUGIN) / "scripts/restore.sh"], env=restored.env,
                       check=True, timeout=15, capture_output=True)
        self.assertEqual(restored.run("list-panes", "-t", "first:0", "-F", GEOMETRY), expected)
        self.assertEqual(len(restored.run("list-panes", "-a").splitlines()), 4)
        for index, pane in enumerate(("first:0.0", "first:0.1", "first:0.2", "other:0.0")):
            self.assertIn(f"work-{index}", restored.run("capture-pane", "-pt", pane, "-S", "-"))

    def test_registration_undo_foreign_binding_hooks_and_no_panel(self) -> None:
        s, script = self.fake()
        server = Server.connect(s.socket)
        s.run("set", "-g", "@resurrect-hook-post-save-all", "custom")
        s.cli("install")
        s.cli("install")
        subprocess.run([resurrect.WRAPPER, "quiet"], env=s.env, check=True, timeout=4)
        self.assertEqual((s.home / "started").read_text(), "quiet\n")
        self.assertEqual(s.run("show", "-gv", "@resurrect-hook-post-save-all"), "custom")
        s.cli("disable")
        self.assertEqual(s.run("show", "-gv", resurrect.OPTION), str(script))
        self.assertEqual(resurrect.binding(server), str(script))
        s.run("bind", "C-s", "run-shell", "mine")
        s.cli("install")
        self.assertIn("C-s bypasses", s.cli("doctor"))
        self.assertEqual(resurrect.binding(server), "mine")
        self.assertEqual(s.run("show", "-gv", resurrect.OPTION), str(resurrect.WRAPPER))
        s.run("set", "-g", resurrect.OPTION, "custom", ";", "bind", "C-s", "run-shell", "new")
        s.cli("disable")
        self.assertEqual(s.run("show", "-gv", resurrect.OPTION), "custom")
        self.assertEqual(resurrect.binding(server), "new")

    def test_missing_custom_and_recursive_scripts(self) -> None:
        s = self.scratch()
        loop = s.home / "tmux-resurrect/scripts/save.sh"
        loop.parent.mkdir(parents=True)
        loop.symlink_to(resurrect.WRAPPER)
        for path in ("", "/bin/true", str(loop), str(s.home / "missing/tmux-resurrect/scripts/save.sh")):
            s.run("set", "-g", resurrect.OPTION, path)
            s.cli("install")
            self.assertIn("save protection unavailable", s.cli("doctor"))
            self.assertEqual(s.run("show", "-gv", resurrect.OPTION), path)

    def test_failure_timeout_and_single_work_zoom(self) -> None:
        s, script = self.fake("exit 17")
        _, pane = self.open(s)
        s.run("resize-pane", "-Zt", "%0")
        server = Server.connect(s.socket)
        self.assertEqual(resurrect.save(server, []), 17)
        self.assertNotIn("@am_save_views", s.run("show", "-s"))
        replacement = self.panel(s, previous=pane)
        self.assertEqual(s.run("display", "-pt", "@0", "#{window_zoomed_flag}:#{pane_id}"), "1:%0")
        script.write_text("#!/bin/sh\nsleep 30\n")
        with self.assertRaisesRegex(TmuxError, "timed out"):
            resurrect.save(server, ["quiet"], timeout=0.1)
        self.panel(s, previous=replacement)
        self.assertEqual(s.run("display", "-pt", "@0", "#{window_zoomed_flag}:#{pane_id}"), "1:%0")

    def blocked(self, *, selected: bool = False) -> tuple[Scratch, Terminal, subprocess.Popen]:
        s, _ = self.fake('while [ ! -f "$HOME/release" ]; do sleep 0.05; done')
        if selected:
            s.run("split-window", "-dh", "sleep 600")
        client, pane = self.open(s)
        if selected:
            s.run("select-pane", "-t", pane)
        child = self.start_save(s)
        self.assertEqual(s.run("display", "-p", "#{window_panes}"), "2" if selected else "1")
        return s, client, child

    def start_save(self, s: Scratch) -> subprocess.Popen:
        child = subprocess.Popen([resurrect.WRAPPER, "quiet"], env=s.env)
        self.addCleanup(child.wait, 5)
        self.addCleanup((s.home / "release").touch)
        eventually((s.home / "started").exists)
        return child

    def save_with_unread_work(self) -> tuple[Scratch, str, subprocess.Popen]:
        s, _ = self.fake('while [ ! -f "$HOME/release" ]; do sleep 0.05; done')
        s.agent("codex", "fixture")
        _, panel = self.open(s)
        s.enqueue(Event.PROMPT, wake=True)
        s.run("select-pane", "-t", panel)

        def mark() -> str:
            return s.run("display", "-pt", "%0", "#{@am_mark}")

        eventually(lambda: mark() == "R")
        s.enqueue(Event.STOP, wake=True)
        eventually(lambda: mark() == "D", 5)
        return s, panel, self.start_save(s)

    def test_hidden_panel_does_not_acknowledge_work(self) -> None:
        s, panel, child = self.save_with_unread_work()

        def mark() -> str:
            return s.run("display", "-pt", "%0", "#{@am_mark}")

        s.cli("scan")
        self.assertEqual(mark(), "D")
        (s.home / "release").touch()
        self.assertEqual(child.wait(5), 0)
        replacement = self.panel(s, previous=panel)
        s.cli("scan")
        self.assertEqual(s.run("display", "-p", "#{pane_id}"), replacement)
        self.assertNotIn("@am_save_views", s.run("show", "-s"))
        self.assertEqual(mark(), "D")
        s.run("select-pane", "-t", "%0")
        s.cli("scan")
        self.assertEqual(mark(), "")


    def test_other_viewer_and_picker_during_save(self) -> None:
        s, _, child = self.save_with_unread_work()
        server = Server.connect(s.socket)
        with server.writer():
            other = s.attach()
            viewer = next(c for c in inventory.clients(server) if c.name == other.name)
            token = "@am_picker_" + viewer.key
            s.run("set", "-s", token, str(os.getpid()))
        s.cli("scan")
        self.assertEqual(s.run("display", "-pt", "%0", "#{@am_mark}"), "D")
        self.assertEqual(s.run("show", "-sv", token), str(os.getpid()))
        s.run("set", "-su", token)
        s.cli("scan")
        self.assertEqual(s.run("display", "-pt", "%0", "#{@am_mark}"), "")
        (s.home / "release").touch()
        self.assertEqual(child.wait(5), 0)

    def test_overlapping_save_and_toggle(self) -> None:
        s, client, child = self.blocked()
        with self.assertRaises(BlockingIOError):
            resurrect.save(Server.connect(s.socket), [])
        client.send(b"\x02B")
        eventually(lambda: not s.run("show", "-sqv", "@am_side_0"))
        (s.home / "release").touch()
        self.assertEqual(child.wait(5), 0)
        s.cli("scan")
        self.assertEqual(s.run("display", "-p", "#{window_panes}"), "1")

    def test_interrupted_wrapper_holds_gate_through_reload(self) -> None:
        s, _, child = self.blocked(selected=True)
        self.assertTrue(s.run("show", "-sqv", "@am_save_views"))
        child.kill()
        child.wait(3)
        s.cli("install")
        s.cli("scan")
        self.assertEqual(s.run("display", "-p", "#{window_panes}"), "2")
        (s.home / "release").touch()
        self.panel(s)
        self.assertNotIn("@am_save_views", s.run("show", "-s"))

    def test_focus_and_layout_changes_during_save(self) -> None:
        s, _, child = self.blocked(selected=True)
        s.run("select-pane", "-t", "%1", ";", "resize-pane", "-t", "%1", "-x", "27")
        work = s.run("list-panes", "-F", GEOMETRY)
        (s.home / "release").touch()
        self.assertEqual(child.wait(5), 0)
        self.panel(s)
        self.assertEqual(s.run("display", "-p", "#{pane_id}"), "%1")
        s.cli("disable")
        self.assertEqual(s.run("list-panes", "-F", GEOMETRY), work)

    def test_session_removed_during_save(self) -> None:
        s, client, child = self.blocked()
        s.run("new", "-ds", "other", "sleep 600", ";", "kill-session", "-t", "first")
        client.read(1)
        (s.home / "release").touch()
        self.assertEqual(child.wait(5), 0)
        self.assertEqual(s.run("list-sessions", "-F", "#{session_name}"), "other")
        self.assertFalse(resurrect.launches(Server.connect(s.socket)))

    def test_disable_during_save(self) -> None:
        s, _, child = self.blocked()
        s.cli("disable")
        (s.home / "release").touch()
        self.assertEqual(child.wait(5), 0)
        self.assertFalse(s.run("show", "-sqv", "@am_epoch"))
        self.assertFalse(resurrect.launches(Server.connect(s.socket)))

    def test_do_not_kill_replacement_or_save_partial_hide(self) -> None:
        s, _ = self.fake()
        _, pane = self.open(s)
        cleanup = sidebar.cleanup

        def replace(server: Server, **kwargs: object) -> None:
            s.run("respawn-pane", "-kt", pane, "sleep", "600")
            cleanup(server, **kwargs)

        with patch.object(sidebar, "cleanup", replace), self.assertRaises(TmuxError):
            resurrect.save(Server.connect(s.socket), [])
        self.assertEqual(s.run("display", "-pt", pane, "#{pane_current_command}"), "sleep")
        self.assertFalse((s.home / "started").exists())
