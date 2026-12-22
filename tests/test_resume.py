import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from monitor import inventory, process, report, restore, resume, resurrect, sidebar
from monitor.tmux import Server, TmuxError
from tests.support import CLI, ROOT, Scratch, eventually

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
AGENT = """#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
home = Path.home()
agent = Path(sys.argv[0]).name
if len(sys.argv) > 1:
    with (home / "calls").open("a") as log:
        print(json.dumps([agent, *sys.argv[1:], os.getcwd()]), file=log)
    sys.exit(17)
print("synthetic", flush=True)
for line in sys.stdin:
    route, event, session, turn = json.loads(line)
    payload = dict(hook_event_name=event, session_id=session, turn_id=turn)
    subprocess.run([HOOK, "--agent", agent, route], input=json.dumps(payload).encode(), check=True)
    (home / (os.environ["TMUX_PANE"] + ".done")).touch()
"""


class Fixture(unittest.TestCase):
    def wait_for_shell(self) -> None:
        # macOS runs /bin/sh as bash and tmux reports the underlying executable.
        shells = ("sh", "bash") if sys.platform == "darwin" else ("sh",)
        eventually(lambda: self.s.run("display", "-p", "#{pane_current_command}") in shells)

    def setUp(self) -> None:
        self.s = Scratch(socket_name="sock")
        self.addCleanup(self.s.close)
        home = self.s.home
        tools = home / "bin"
        tools.mkdir()
        for tool in ("tmux", "python3"):
            (tools / tool).symlink_to(shutil.which(tool))
        if sys.platform == "darwin":
            shell = Path("/bin/bash")
        else:
            shell = tools / "sh"
            shell.write_text('#!/bin/sh\nexec /bin/sh "$@"\n')
            shell.chmod(0o700)
        self.s.env.update(SHELL=str(shell), PATH=f"{tools}:/usr/bin:/bin", XDG_STATE_HOME=str(home / "state"))
        for kind in ("codex", "claude"):
            self.assertIsNone(shutil.which(kind, path=self.s.env["PATH"]))
            script = tools / kind
            script.write_text(AGENT.replace("HOOK", repr(str(ROOT / "bin/agent-monitor-hook"))))
            script.chmod(0o700)
        self.calls = home / "calls"
        self.calls.touch()
        env = patch.dict(os.environ, XDG_STATE_HOME=self.s.env["XDG_STATE_HOME"])
        env.start()
        self.addCleanup(env.stop)
        self.start()

    def start(self, command: str | None = "sleep 600") -> None:
        self.s.env.pop("TMUX", None)
        self.s.start(command)
        self.s.env["TMUX"] = self.s.run("display", "-p", "#{socket_path},#{pid},0")

    def install(self, mode: str = "manual") -> None:
        self.s.run("set", "-g", "@agent-monitor-resume", mode)
        self.s.cli("install")
        self.server = Server.connect(self.s.socket)

    def agent(self, kind: str = "codex", pane: str = "%0", cwd: Path | None = None) -> None:
        self.s.respawn_agent(pane, kind, ready="synthetic", cwd=cwd)

    def hook(self, session: object, route: str = "capture", pane: str = "%0", *, turn: str = "") -> None:
        event = {"busy": "UserPromptSubmit", "capture": "SessionStart", "clear": "SessionEnd"}[route]
        eventually(self.s.dispatch(pane, json.dumps([route, event, session, turn])).exists)

    def latest(self) -> resume.Snapshot:
        snap = resume.read(resume.path()).latest
        assert snap
        return snap

    def saved(self) -> list[str]:
        self.s.cli("resume", "save")
        return [chat.uuid for chat in self.latest().chats]


class Capture(Fixture):
    def test_disabled_and_invalid_modes_never_capture(self) -> None:
        self.agent()
        for mode in ("off", "invalid"):
            self.install(mode)
            self.hook(A)
            with self.assertRaises(TmuxError):
                resume.save(self.server)
            self.assertFalse(Path(self.s.env["XDG_STATE_HOME"]).exists())

    def test_capture_uses_fresh_owner_after_ignored_shell(self) -> None:
        self.install()
        with self.server.writer():
            self.agent()
            self.s.run("set", "-pt", "%0", "@am_ignore", "1")
            self.hook(A)
            self.assertEqual(len(resume.collect(self.server).chats), 1)
            self.agent()
            self.assertFalse(resume.collect(self.server).chats)

    def test_rejected_prompt_cannot_replace_pending_chat(self) -> None:
        self.install()
        self.agent()
        self.hook(A, "busy", turn="one")
        self.s.cli("scan")
        with self.server.writer():
            self.hook(B, "busy", turn="two")
            self.hook(A, "busy", turn="one")
        self.assertEqual(self.saved(), [B])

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
        self.assertEqual(self.saved(), [A])

    def test_stale_turn_cannot_clear_current_chat(self) -> None:
        self.install()
        self.agent()
        session = A.replace("1", "a")
        self.hook(session, "busy", turn="first")
        self.hook(session, "busy", turn="second")
        self.assertEqual(self.saved(), [session])
        revision = self.s.run("show", "-pqv", "@am_chat_revision")
        for stale in (session, session.upper()):
            self.hook(stale, "clear", turn="first")
            self.assertEqual(self.s.run("show", "-pqv", "@am_chat_revision"), revision)
            self.assertEqual(self.saved(), [session])
        self.hook(session.upper(), "clear", turn="second")
        self.assertFalse(self.saved())
        self.hook(B)
        self.hook(B, "clear", turn="capture-only")
        self.assertFalse(self.saved())

    def test_capture_order_invalidation_and_privacy(self) -> None:
        self.install()
        self.agent()
        self.hook(A)
        self.assertEqual(self.saved(), [A])
        self.hook(B, "busy")
        self.hook(A, "clear")
        self.assertEqual(self.saved(), [B])
        for value in ("", "junk", None, B):
            self.hook(B)
            revision = time.monotonic_ns()
            self.hook(value, "clear")
            self.assertIsNone(resume.previous_revision(self.server, "%0", revision))
            self.assertFalse(self.saved())
        self.hook(A)
        self.hook("bad", "busy")
        self.assertFalse(self.saved())
        self.hook(B)
        with resume.locked():
            self.hook(A)
        self.hook(A, "clear")
        self.assertFalse(self.saved())
        self.hook(B)
        before = resume.collect(self.server)
        self.hook(A)
        resume.publish(self.server, resume.begin(protected=False), before)
        self.assertFalse(self.latest().chats)
        self.assertEqual(self.saved(), [A])
        self.install()
        self.assertEqual(self.saved(), [A])
        self.s.cli("disable")
        self.install()
        self.s.wait_for_bootstrap()
        self.assertFalse(self.saved())
        self.assertFalse(resume.read(resume.path()).live)
        for command in (("show", "-p"), ("show", "-s"), ("display", "-p", "#{pane_start_command}")):
            output = self.s.run(*command)
            self.assertNotIn(A, output)
            self.assertNotIn(B, output)

    def test_clear_and_invalid_storage(self) -> None:
        self.install()
        self.agent()
        self.hook(A)
        ticket = resume.begin(protected=True)
        before = resume.collect(self.server)
        subprocess.run([CLI, "resume", "clear"], check=True,
                       env=dict(self.s.env, TMUX=""), timeout=5)
        with self.assertRaises(TmuxError):
            resume.publish(self.server, ticket, before)
        file = resume.path()
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(file.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn(A, file.read_text())
        for invalid in ("{}", "[]", "x" * (resume.LIMIT + 1)):
            file.write_text(invalid)
            with self.assertRaises(TmuxError):
                resume.read(file)
            resume.clear()
        file.chmod(0o644)
        with self.assertRaises(TmuxError):
            resume.read(file)
        file.unlink()
        file.symlink_to(self.calls)
        with self.assertRaises(OSError):
            resume.clear()


class Manual(Fixture):
    def test_empty_live_picker_and_literal_cwd(self) -> None:
        self.install()
        cwd = self.s.home / "quote's #(touch BAD) dir"
        cwd.mkdir()
        self.agent(cwd=cwd)
        self.s.run("split-window", "-d", "sleep 600")
        self.agent("claude", "%1")
        self.hook(A)
        self.hook(B, pane="%1")
        self.assertEqual(self.saved(), [A, B])
        self.s.run("respawn-pane", "-kt", "%0", "sleep 600", ";", "kill-pane", "-t", "%1")
        self.s.cli("scan")
        client = self.s.attach()
        for index in (0, 1):
            client.send(b"\x02G")
            client.read_until(b"No matching agents")
            client.send(b"r")
            client.read_until(b"Saved chats")
            client.send(b"j" * index + b"\r")
            eventually(lambda: len(self.calls.read_text().splitlines()) == index + 1)
            self.wait_for_shell()
            self.assertNotIn((A, B)[index], self.s.run("display", "-p", "#{pane_start_command}"))
        self.assertEqual([json.loads(line) for line in self.calls.read_text().splitlines()],
                         [["codex", "resume", A, str(cwd.resolve())],
                          ["claude", "--resume", B, str(self.s.home.resolve())]])
        self.assertFalse((self.s.home / "BAD").exists())

    def test_configured_command_runs_with_its_flags_or_explains(self) -> None:
        self.install()
        self.agent()
        self.hook(A)
        self.saved()
        for command, reason in (("missing --flag", "missing is not an executable on PATH"),
                                ("codex 'open", "No closing quotation"),
                                ("""sh -c 'codex --search "$@"' alias""", None)):
            self.s.run("set", "-g", "@agent-monitor-resume-codex", command)
            pane = self.s.run("new-window", "-P", "-F", "#{pane_id}", resume.LAUNCH, self.latest().generation, "0")
            if reason:
                self.s.capture_until(pane, reason)
        eventually(self.calls.read_text)
        call, = self.calls.read_text().splitlines()
        self.assertEqual(json.loads(call)[:-1], ["codex", "--search", "resume", A])

    def test_missing_executable_directory_and_snapshot_return_to_shell(self) -> None:
        self.install()
        cwd = self.s.home / "gone"
        cwd.mkdir()
        self.agent(cwd=cwd)
        self.hook(A)
        self.saved()
        snap = self.latest()
        self.s.run("respawn-pane", "-kt", "%0", "sleep 600")
        exe = self.s.home / "bin/codex"
        for action in (lambda: exe.chmod(0o600), cwd.rmdir, resume.clear):
            action()
            self.s.run("new-window", resume.LAUNCH, snap.generation, "0")
            self.wait_for_shell()
            self.assertFalse(self.calls.read_text())
            exe.chmod(0o700)


PLUGIN = os.environ.get("AM_RESURRECT_PLUGIN")
CONTINUUM = os.environ.get("AM_CONTINUUM_PLUGIN")


@unittest.skipUnless(PLUGIN, "set AM_RESURRECT_PLUGIN")
class Protected(Fixture):
    def configure(self, edge: str = "right", start: str = "off", custom: bool = False) -> None:
        s = self.s
        s.run("set", "-g", "@agent-monitor-side-mode", "session",
              ";", "set", "-g", "@agent-monitor-side-position", edge,
              ";", "set", "-g", "@agent-monitor-side-start", start,
              ";", "set", "-g", "@agent-monitor-resurrect", "on",
              ";", "set", "-g", "@resurrect-dir", str(s.home / "saved"),
              ";", "set", "-g", "@resurrect-capture-pane-contents", "on")
        subprocess.run([Path(PLUGIN) / "resurrect.tmux"], check=True, env=s.env, timeout=5)
        if custom:
            s.run("bind", "C-r", "run-shell", "mine")
        self.install("auto")
        self.assertEqual(s.run("show", "-gv", resurrect.RESTORE_OPTION), str(resurrect.RESTORE))

    def run_script(self, script: Path, *args: str) -> None:
        subprocess.run([script, *args], env=self.s.env, check=True, timeout=20, capture_output=True)

    def save(self) -> None:
        self.run_script(resurrect.WRAPPER, "quiet")
        self.assertTrue(self.latest().layout)

    def restart(self, command: str | None = None) -> None:
        self.s.stop()
        self.start(command)

    def panel(self) -> str:
        launch = sidebar.Launch.parse("$0", self.s.run("show", "-sqv", "@am_side_0"))
        return launch.pane if launch else ""

    def test_registration_and_restore_with_scrollback(self) -> None:
        self.configure("left")
        self.agent()
        self.hook(A)
        self.s.run("split-window", "-d", "sleep 600")
        self.agent("claude", "%1")
        self.hook(B, pane="%1")
        client = self.s.attach()
        client.send(b"\x02B")
        eventually(self.panel)
        self.save()
        self.assertEqual([c.uuid for c in self.latest().chats], [A, B])
        self.restart()
        self.configure()
        self.s.cli("install")
        self.assertEqual(resurrect.binding(self.server, "C-r"), resurrect.RESTORE_KEY)
        client = self.s.attach()
        client.send(b"\x02\x12")
        eventually(self.panel, 12)
        eventually(lambda: len(self.calls.read_text().splitlines()) == 2)
        self.assertEqual(sorted(json.loads(line)[:3] for line in self.calls.read_text().splitlines()),
                         [["claude", "--resume", B], ["codex", "resume", A]])
        for pane in ("first:0.0", "first:0.1"):
            self.assertIn("synthetic", self.s.run("capture-pane", "-pt", pane, "-S-"))
        self.s.cli("disable")
        self.assertEqual(resurrect.binding(self.server, "C-r"), str(Path(PLUGIN) / "scripts/restore.sh"))

    def test_invalid_resume_state_still_saves_layout(self) -> None:
        self.configure()
        resume.path().write_text("invalid")
        self.run_script(resurrect.WRAPPER, "quiet")
        self.assertIn("pane\tfirst", (self.s.home / "saved/last").read_text())

    def test_stale_chat_after_ineligible_identical_save(self) -> None:
        self.configure()
        self.s.run("rename-window", "work")
        self.s.run("set", "-g", "@resurrect-capture-pane-contents", "off")
        self.agent()
        self.hook(A)
        self.save()
        previous = (self.s.home / "saved/last").resolve()
        self.hook(B)
        time.sleep(1.05)
        resume.path().chmod(0o644)
        self.run_script(resurrect.WRAPPER, "quiet")
        resume.path().chmod(0o600)
        self.assertEqual((self.s.home / "saved/last").resolve(), previous)
        self.restart()
        self.configure()
        self.run_script(resurrect.RESTORE)
        self.assertNotIn("agent-monitor-launch", self.s.run("display", "-p", "#{pane_start_command}"))
        self.assertFalse(self.calls.read_text())

    def test_repeat_and_occupied_single_pane(self) -> None:
        self.configure()
        self.s.run("set", "-g", "@resurrect-capture-pane-contents", "off")
        self.agent()
        self.hook(A)
        self.save()
        self.restart()
        self.configure()
        self.s.run("set", "-g", "@resurrect-capture-pane-contents", "off")
        self.run_script(resurrect.RESTORE)
        eventually(lambda: self.calls.read_text())
        self.run_script(resurrect.RESTORE)
        self.s.cli("install")
        self.run_script(resurrect.RESTORE)
        self.assertNotIn("agent-monitor-launch", self.s.run("display", "-p", "#{pane_start_command}"))
        self.restart("sleep 600")
        self.configure()
        self.s.run("set", "-g", "@resurrect-capture-pane-contents", "off")
        self.run_script(resurrect.RESTORE)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    @unittest.skipUnless(CONTINUUM, "set AM_CONTINUUM_PLUGIN")
    def test_continuum_toggled_off_with_left_panel_open(self) -> None:
        self.configure()
        self.agent()
        self.hook(B)
        self.save()
        self.restart()
        self.configure("left", "on", custom=True)
        self.assertIn("C-r bypasses", self.s.cli("doctor"))
        self.s.attach()
        eventually(self.panel)
        self.s.run("set", "-g", "@continuum-restore", "on")
        # Limit continuum's other-server probe to this fixture.
        ps = self.s.home / "bin/ps"
        ps.write_text('#!/bin/sh\n[ "$1" = -u ] && exit 0\nexec /bin/ps "$@"\n')
        ps.chmod(0o700)
        self.run_script(Path(CONTINUUM) / "scripts/continuum_restore.sh")
        eventually(lambda: self.calls.read_text())
        self.s.cli("scan")
        self.assertFalse(self.s.run("show", "-sqv", "@am_side_0"))
        self.assertEqual(self.s.run("show", "-v", "@am_side_seen"), "1")
        self.s.cli("disable")
        self.assertEqual(resurrect.binding(self.server, "C-r"), "mine")

    def test_unchanged_layout_replaces_chat_then_clears(self) -> None:
        self.configure()
        self.s.run("rename-window", "work")
        self.agent()
        self.hook(A)
        self.save()
        signature = self.latest().layout
        for session, route, expected in ((B, "capture", [B]), (B, "clear", [])):
            self.hook(session, route)
            time.sleep(1.05)
            self.save()
            self.assertEqual(self.latest().layout, signature)
            self.assertEqual([c.uuid for c in self.latest().chats], expected)
        self.assertEqual(self.latest().panels, {"first": False})
        self.restart()
        self.configure()
        self.run_script(resurrect.RESTORE)
        self.assertFalse(self.calls.read_text())

    def test_changed_layout_partial_failure_and_failed_verification(self) -> None:
        self.configure()
        (self.s.home / "saved/restore").mkdir(parents=True)
        self.agent()
        self.hook(A)
        self.save()
        last = self.s.home / "saved/last"
        run = resurrect.run
        for failure in ("partial", "verify", "drift"):
            self.restart()
            self.configure()
            calls = []

            def interrupt(script: Path, args: list[str], fd: int, timeout: float) -> int:
                calls.append(script)
                if failure == "drift":
                    last.write_text(last.read_text() + "\n")
                status = run(script, args, fd, timeout)
                if failure == "verify":
                    resume.clear()
                return 17 if failure == "partial" else status

            with patch.dict(os.environ, self.s.env), patch.object(resurrect, "run", interrupt):
                status = restore.restore(self.server, False)
            self.assertEqual(status, 17 if failure == "partial" else 0)
            self.assertEqual(calls, [Path("bash")])
            self.wait_for_shell()
            self.assertFalse(self.calls.read_text())
            if failure == "verify":
                self.agent(pane=self.s.run("display", "-p", "#{pane_id}"))
                self.hook(A, pane=self.s.run("display", "-p", "#{pane_id}"))
                time.sleep(1.05)
                self.save()
            if failure == "drift":
                self.assertNotIn("agent-monitor-launch", self.s.run("display", "-p", "#{pane_start_command}"))

    def test_unrelated_replay_and_delayed_launcher_after_left_split(self) -> None:
        self.configure()
        self.agent()
        self.hook(A)
        self.s.run("rename-session", "longfirst", ";", "new", "-ds", "first", "sleep 600")
        ps = self.s.home / "bin/ps"
        lines = self.s.run("list-panes", "-a", "-F", "#{pane_pid} #{session_name}").splitlines()
        ps.write_text("#!/bin/sh\nif [ \"$1\" = -ao ]; then\n" + "".join(
            f"echo '{pid} touch {self.s.home / (name + '.replayed')}'\n"
            for pid, name in (line.split() for line in lines)) + 'else exec /bin/ps "$@"; fi\n')
        ps.chmod(0o700)
        self.s.run("set", "-g", "@resurrect-capture-pane-contents", "off")
        self.s.attach("longfirst").send(b"\x02B")
        eventually(self.panel)
        self.save()
        self.restart()
        self.s.run("rename-session", "longfirst")
        self.configure("left")
        self.s.run("set", "-g", "@resurrect-processes", "touch",
                   ";", "set", "-g", "@resurrect-capture-pane-contents", "off")
        self.s.attach("longfirst")
        slow = self.s.home / "delayed"
        slow.write_text(f'#!/bin/sh\nwhile [ ! -e "$HOME/go" ]; do sleep 0.1; done\nexec {resume.LAUNCH} "$@"\n')
        slow.chmod(0o700)
        with patch.dict(os.environ, self.s.env), patch.object(resume, "LAUNCH", str(slow)):
            self.assertEqual(restore.restore(self.server, False), 0)
        side = eventually(self.panel)
        self.assertEqual(self.s.run("display", "-pt", side, "#{pane_left}"), "0")
        self.assertFalse(self.calls.read_text())
        (self.s.home / "go").touch()
        eventually(lambda: self.calls.read_text())
        eventually((self.s.home / "first.replayed").exists)
        self.assertFalse((self.s.home / "longfirst.replayed").exists())
