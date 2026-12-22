import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from monitor import inventory, process, report, resume, resurrect, sidebar
from monitor.tmux import Server
from tests.support import ROOT, Scratch, eventually

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
PLUGIN = os.environ.get("AM_RESURRECT_PLUGIN")
AGENT = """#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
home = Path.home()
agent = Path(sys.argv[0]).name
if len(sys.argv) > 1:
    with (home / "calls").open("a") as log:
        print(agent, *sys.argv[1:], file=log)
print("synthetic", flush=True)
for line in sys.stdin:
    route, event, session, turn = json.loads(line)
    payload = dict(hook_event_name=event, session_id=session, turn_id=turn)
    subprocess.run([HOOK, "--agent", agent, route], input=json.dumps(payload).encode(), check=True)
    (home / (os.environ["TMUX_PANE"] + ".done")).touch()
"""


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.s = Scratch(socket_name="sock")
        self.addCleanup(self.s.close)
        home = self.s.home
        tools = home / "bin"
        tools.mkdir()
        for tool in ("tmux", "python3"):
            (tools / tool).symlink_to(shutil.which(tool))
        self.s.env.update(SHELL="/bin/bash" if sys.platform == "darwin" else "/bin/sh", PATH=f"{tools}:/usr/bin:/bin")
        for kind in ("codex", "claude"):
            script = tools / kind
            script.write_text(AGENT.replace("HOOK", repr(str(ROOT / "bin/agent-monitor-hook"))))
            script.chmod(0o700)
        (home / ".profile").write_text(f"PATH='{self.s.env['PATH']}'\n")
        self.calls = home / "calls"
        self.calls.touch()
        self.start()

    def start(self, command: str | None = "sleep 600") -> None:
        self.s.env.pop("TMUX", None)
        self.s.start(command)
        self.s.env["TMUX"] = self.s.run("display", "-p", "#{socket_path},#{pid},0")

    def install(self, mode: str = "on") -> None:
        self.s.run("set", "-g", "@agent-monitor-resurrect", mode)
        self.s.cli("install")
        self.server = Server.connect(self.s.socket)

    def agent(self, kind: str = "codex", pane: str = "%0") -> None:
        self.s.respawn_agent(pane, kind, ready="synthetic")

    def hook(self, session: object, route: str = "capture", pane: str = "%0", *, turn: str = "") -> None:
        event = {"busy": "UserPromptSubmit", "capture": "SessionStart", "clear": "SessionEnd"}[route]
        eventually(self.s.dispatch(pane, json.dumps([route, event, session, turn])).exists)

    def commands(self) -> list[str]:
        return [pane.command for pane in resume.live_panes(self.server).values()]


class Capture(Fixture):
    def test_capture_needs_resurrect_and_turning_it_off_forgets(self) -> None:
        self.agent()
        for mode, captured in (("off", False), ("on", True), ("off", False)):
            self.install(mode)
            self.assertFalse(self.s.run("show", "-pqv", resume.CHAT))
            self.hook(A)
            self.assertEqual(A in self.s.run("show", "-pqv", resume.CHAT), captured)

    def test_replaced_agent_does_not_inherit_the_chat(self) -> None:
        self.install()
        self.agent()
        self.hook(A)
        self.assertEqual(self.commands(), ["codex resume " + A])
        self.agent()
        self.assertEqual(self.commands(), ["codex resume"])

    def test_rejected_prompt_cannot_replace_pending_chat(self) -> None:
        self.install()
        self.agent()
        self.hook(A, "busy", turn="one")
        self.s.cli("scan")
        with self.server.writer():
            self.hook(B, "busy", turn="two")
            self.hook(A, "busy", turn="one")
        self.assertEqual(self.commands(), ["codex resume " + B])

    def test_older_session_end_cannot_clear_newer_progress(self) -> None:
        self.install()
        self.agent()
        self.hook(A, "busy")
        ref = inventory.read_pane(self.server, "%0")
        owner = process.identify(ref, process.snapshot([ref]))
        with (patch.dict(os.environ, TMUX=self.s.env["TMUX"], TMUX_PANE="%0"),
              patch.object(process, "reporter", return_value=owner)):
            revision = time.monotonic_ns()
            report.submit("codex", "PostToolUse", A, "")
            report.submit("codex", "SessionEnd", A, "", revision=revision)
        self.assertEqual(self.commands(), ["codex resume " + A])

    def test_order_invalidation_reload_and_disable(self) -> None:
        self.install()
        self.agent()
        session = A.replace("1", "a")
        self.hook(session, "busy", turn="first")
        self.hook(session, "busy", turn="second")
        for stale in (session, session.upper()):
            self.hook(stale, "clear", turn="first")
        self.assertEqual(self.commands(), ["codex resume " + session])
        self.hook(session.upper(), "clear", turn="second")
        self.assertEqual(self.commands(), ["codex resume"])
        self.hook(B)
        self.hook(A, "clear")
        self.install()
        self.assertEqual(self.commands(), ["codex resume " + B])
        for value in ("", "junk", None, B):
            self.hook(B)
            self.hook(value, "clear")
            self.assertEqual(self.commands(), ["codex resume"])
        self.hook(A)
        self.hook("bad", "busy")
        self.assertEqual(self.commands(), ["codex resume"])
        self.hook(A)
        self.s.cli("disable")
        self.assertFalse(self.s.run("show", "-pqv", resume.CHAT))


class SavedRowsTest(unittest.TestCase):
    def test_only_verified_agents_resume_and_only_once(self) -> None:
        def row(index: int, command: str, cwd: str = "/my dir") -> str:
            return "\t".join(["pane", "s", "1", "1", ":*", str(index), "title", ":" + cwd.replace(" ", "\\ "),
                              "1", "x", ":" + command])

        def live(pane: str, command: str = "", cwd: str = "/my dir") -> resume.LivePane:
            return resume.LivePane(pane, cwd, command)

        lines = [row(0, "claude --old"), row(1, "claude --old"), row(2, "codex exec x"), row(3, "nvim claude"), row(4, ""),
                 "window\ts\tclaude", ""]
        panes = {("s", "1", "0"): live("%0", "CC --resume " + A), ("s", "1", "1"): live("%0", "CC --resume " + A),
                 ("s", "1", "2"): live("%2"), ("s", "1", "3"): live("%3"), ("s", "1", "4"): live("%4")}
        rest = lines[3:]
        self.assertEqual(resume.resumed_lines(lines, panes),
                         [row(0, "CC --resume " + A), row(1, ""), row(2, ""), *rest])
        moved = panes | {("s", "1", "4"): live("%4", cwd="/elsewhere")}
        for unsafe in ({}, moved):
            self.assertEqual(resume.resumed_lines(lines, unsafe), [row(0, ""), row(1, ""), row(2, ""), *rest])
        shifted = row(0, "claude --old").replace("title\t", "")
        self.assertEqual(resume.resumed_lines([shifted], panes), [shifted.rpartition("\t")[0] + "\t:"])


@unittest.skipUnless(PLUGIN, "set AM_RESURRECT_PLUGIN")
class RoundTrip(Fixture):
    def configure(self, start: str = "off") -> None:
        self.s.run("set", "-g", "@agent-monitor-side-start", start,
                   ";", "set", "-g", "@resurrect-dir", str(self.s.home / "saved"),
                   ";", "set", "-g", "@resurrect-processes", "claude codex",
                   ";", "set", "-g", "@resurrect-capture-pane-contents", "on")
        subprocess.run([Path(PLUGIN) / "resurrect.tmux"], check=True, env=self.s.env, timeout=5)
        self.install()

    def run_script(self, script: Path, *args: str) -> None:
        subprocess.run([script, *args], env=self.s.env, check=True, timeout=20, capture_output=True)

    def panel(self) -> str:
        launch = sidebar.Launch.parse("$0", self.s.run("show", "-sqv", "@am_side_0"))
        return launch.pane if launch else ""

    def saved(self) -> list[str]:
        self.run_script(resurrect.WRAPPER, "quiet")
        rows = (self.s.home / "saved/last").read_text().splitlines()
        return [row.split("\t")[10] for row in rows if row.startswith("pane\t")]

    def test_saved_chats_reopen_behind_an_open_panel_and_stay_saved(self) -> None:
        self.configure()
        self.agent()
        self.hook(A)
        self.s.run("split-window", "-d", "sleep 600")
        self.agent("claude", "%1")
        self.assertEqual(self.saved(), [":codex resume " + A, ":claude --resume"])
        self.s.stop()
        self.start(None)
        self.configure("on")
        self.s.attach()
        eventually(self.panel)
        self.run_script(resurrect.RESTORE)
        eventually(lambda: len(self.calls.read_text().splitlines()) == 2, 12)
        eventually(self.panel, 12)
        for pane in ("first:0.0", "first:0.1"):
            self.assertIn("synthetic", self.s.run("capture-pane", "-pt", pane, "-S-"))
        self.assertEqual(self.saved(), [":codex resume " + A, ":claude --resume"])
        self.run_script(resurrect.RESTORE)
        self.assertEqual(sorted(self.calls.read_text().splitlines()), ["claude --resume", "codex resume " + A])

    def test_restore_keeps_a_busy_pane_and_foreign_settings(self) -> None:
        self.configure("on")
        self.agent()
        self.hook(A)
        self.s.attach()
        eventually(self.panel)
        self.saved()
        self.run_script(resurrect.RESTORE)
        self.assertEqual(self.commands()[0] or self.commands()[1], "codex resume " + A)
        self.assertFalse(self.calls.read_text())
        self.s.cli("disable")
        self.assertFalse(self.s.run("show", "-gqv", resume.HOOK_OPTION))
        self.s.run("set", "-g", resume.HOOK_OPTION, "mine", ";", "set", "-g", "@resurrect-processes", "claude")
        self.s.cli("install")
        self.assertIn("chat resume unavailable", self.s.cli("doctor"))
        self.s.cli("disable")
        self.assertEqual(self.s.run("show", "-gv", resume.HOOK_OPTION), "mine")
        self.s.run("set", "-gu", resume.HOOK_OPTION, ";", "set", "-g", "@resurrect-processes",
                   "'~claude->claude --continue'")
        self.s.cli("install")
        doctor = self.s.cli("doctor")
        self.assertIn("replaces the saved claude chat", doctor)
        self.assertIn("add codex to @resurrect-processes", doctor)
