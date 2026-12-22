import fcntl
import io
import json
import os
import pty
import select
import shutil
import subprocess
import termios
import time
import unittest
from unittest.mock import patch

from monitor import alerts, notify
from monitor.model import AlertAction
from monitor.notify import MAX_INPUT, parse
from monitor.tmux import Server, TmuxError
from tests.support import ROOT, Scratch

ASK = dict(hook_event_name="Notification", notification_type="permission_prompt",
           message="App\x1brove\x07?\n\x9c", cwd="/tmp/pr\toject")
PERMISSION = dict(hook_event_name="PermissionRequest")
CLAUDE_OSC = b"\x1b]9;Claude [project]: Approve?\x07"
CODEX_OSC = b"\x1b]9;Codex: needs your attention\x07"


class HookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.s = Scratch()
        self.addCleanup(self.s.close)
        self.root = self.s.home / "monitor's checkout"
        self.entry = self.root / "bin/agent-monitor-hook"
        self.entry.parent.mkdir(parents=True)
        for name in ("agent-monitor-hook", "agent-monitor", "entry.py"):
            shutil.copy(ROOT / "bin" / name, self.entry.parent)
        package = self.root / "monitor"
        package.mkdir()
        (package / "__init__.py").write_text(f"__path__.append({str(ROOT / 'monitor')!r})\n")
        (package / "report.py").write_text("""
import json
from pathlib import Path

def submit(agent, event, session, turn, reason, *, top_level):
    with (Path.home() / 'calls').open('a') as out:
        print(json.dumps([agent, event, session, turn, reason]), file=out)
    raise RuntimeError('simulate a failed report')
""")
        self.calls = self.s.home / "calls"
        self.calls.touch()
        self.output = dict(self.s.env, CLAUDE_NOTIFY_TOAST_VIA="hook-output")

    def invoke(self, command: list[str], data: dict, env: dict[str, str]) -> bytes:
        result = subprocess.run(command, input=json.dumps(data).encode(), env=env, timeout=3,
                                check=True, capture_output=True, start_new_session=True)
        self.assertEqual(result.stderr, b"")
        return result.stdout

    def registrations(self, agent: str) -> dict:
        market = ".claude-plugin" if agent == "claude" else ".agents/plugins"
        entry, = json.loads((ROOT / market / "marketplace.json").read_text())["plugins"]
        source = entry["source"]
        package = ROOT / (source if agent == "claude" else source["path"])
        metadata = json.loads((package / f".{agent}-plugin/plugin.json").read_text())
        self.assertEqual(metadata["name"], entry["name"])
        self.output["CLAUDE_PLUGIN_ROOT"] = str(package)
        return json.loads((package / "hooks/hooks.json").read_text())["hooks"]

    def test_marketplace_commands(self) -> None:
        self.output["TMUX_AGENT_MONITOR_DIR"] = str(self.root)
        for agent, request, osc in (("claude", ASK, CLAUDE_OSC), ("codex", PERMISSION, CODEX_OSC)):
            hooks = self.registrations(agent)
            self.assertEqual(set(hooks), {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd",
                                          request["hook_event_name"]})
            for event, groups in hooks.items():
                with self.subTest(agent=agent, event=event):
                    group, = groups
                    if event == "Notification":
                        self.assertEqual(group["matcher"], "permission_prompt|elicitation_dialog")
                    hook, = group["hooks"]
                    self.assertEqual(hook["type"], "command")
                    attention = event == request["hook_event_name"]
                    payload = request if attention else {"hook_event_name": event}
                    data = dict(payload, session_id="s", turn_id="t", tool_input={"private": "x"})
                    stdout = self.invoke(["sh", "-c", hook["command"]], data, self.output)
                    if attention:
                        self.assertEqual(json.loads(stdout), {"terminalSequence": osc.decode()})
                    else:
                        self.assertEqual(stdout, b"")
                    reason = "permission" if event == "Notification" else None
                    self.assertEqual(json.loads(self.calls.read_text()), [agent, event, "s", "t", reason])
                    self.calls.write_text("")

    def test_exclusive_override_and_checkout_precedence(self) -> None:
        xdg = self.s.home / "config with spaces"
        self.output["XDG_CONFIG_HOME"] = str(xdg)
        fallback = xdg / "tmux/plugins/tmux-agent-monitor"
        fallback.parent.mkdir(parents=True)
        fallback.symlink_to(self.root)
        for agent in ("claude", "codex"):
            command = self.registrations(agent)["Stop"][0]["hooks"][0]["command"]
            for root in ("", str(self.s.home / "missing"), "relative/tmux-agent-monitor"):
                env = dict(self.output, TMUX_AGENT_MONITOR_DIR=root)
                self.invoke(["sh", "-c", command], {"hook_event_name": "Stop"}, env)
            self.assertEqual(self.calls.read_text(), "")
            self.invoke(["sh", "-c", command], {"hook_event_name": "Stop"}, self.output)
            self.assertEqual(json.loads(self.calls.read_text()), [agent, "Stop", "", "", None])
            self.calls.write_text("")
        first = self.s.home / ".tmux/plugins/tmux-agent-monitor"
        first.mkdir(parents=True)
        self.invoke(["sh", "-c", command], {"hook_event_name": "Stop"}, self.output)
        self.assertEqual(self.calls.read_text(), "")

    def test_agent_metadata_preserves_toasts_and_excludes_nested_capture(self) -> None:
        stdout = self.invoke([str(self.entry)], dict(ASK, agent_type="worker"), self.output)
        self.assertEqual(json.loads(stdout), {"terminalSequence": CLAUDE_OSC.decode()})
        self.assertIn("Notification", self.calls.read_text())
        nested = parse(["busy"], b'{"hook_event_name":"UserPromptSubmit","agent_id":"child"}')
        self.assertFalse(nested.top_level)

    def test_legacy_request_toasts_without_reporting(self) -> None:
        stdout = self.invoke(["python3", str(self.entry)], {"message": "Approve?"}, self.output)
        self.assertEqual(json.loads(stdout), {"terminalSequence": "\x1b]9;Claude: Approve?\x07"})
        self.assertEqual(self.calls.read_text(), "")

    def test_reject_invalid_payload_or_route(self) -> None:
        raw = json.dumps(ASK).encode()
        for invalid in (b"not json", b"[]", b"null", b"{}", b"\xff", raw + b" " * MAX_INPUT,
                        b'{"message":"legacy","value":NaN}'):
            self.assertIsNone(parse([], invalid))
        for args, data in (
            ([], dict(ASK, notification_type="idle_prompt")), ([], dict(ASK, agent="codex")),
            ([], dict(ASK, notification_type=[])),
            ([], dict(ASK, hook_event_name=None)), ([], dict(ASK, message=[])),
            ([], dict(ASK, session_id={})), ([], dict(message="legacy", notification_type="idle")),
            ([], dict(hook_event_name="Notification")), ([], PERMISSION), (["--agent", "codex"], ASK),
            (["busy"], dict(hook_event_name="Stop")), (["done"], dict(hook_event_name="SessionEnd")),
            (["clear"], ASK), (["--agent", "other"], ASK), (["unknown"], ASK),
        ):
            with self.subTest(args=args, data=data):
                self.assertIsNone(parse(args, json.dumps(data).encode()))

    def test_reject_oversize_without_truncating_into_a_valid_request(self) -> None:
        raw = json.dumps(ASK).encode().ljust(MAX_INPUT, b" ") + b"x"
        result = subprocess.run([str(self.entry)], input=raw, env=self.output, timeout=3,
                                capture_output=True, check=True)
        self.assertEqual((result.stdout, result.stderr), (b"", b""))
        self.assertEqual(self.calls.read_text(), "")

    def tmux_env(self, base: dict[str, str]) -> dict[str, str]:
        return dict(base, TMUX=self.s.run("display", "-p", "#{socket_path},#{pid},0"), TMUX_PANE="%0")

    def test_direct_client_tty(self) -> None:
        self.s.start()
        client = self.s.attach()
        env = self.tmux_env(self.s.env)
        for args, data, expected in (
            ([], dict(ASK, notification_type="elicitation_dialog"), CLAUDE_OSC),
            (["--agent", "codex"], PERMISSION, CODEX_OSC),
            (["busy"], {"hook_event_name": "PostToolUse"}, b""),
            (["done"], {"hook_event_name": "Stop"}, b""),
            (["clear"], {"hook_event_name": "SessionEnd"}, b""),
            ([], dict(ASK, notification_type="idle_prompt"), b""),
        ):
            with self.subTest(data=data):
                self.assertEqual(self.invoke([str(self.entry), *args], data, env), b"")
                output = client.read()
                self.assertEqual(output.count(b"\x1b]9;"), int(bool(expected)))
                self.assertIn(expected, output)
                self.assertNotIn(b"\x1bPtmux;", output)
        self.assertEqual(len(self.calls.read_text().splitlines()), 5)
        self.assertEqual(json.loads(self.calls.read_text().splitlines()[0])[-1], "question")

    def test_hook_toast_during_scan(self) -> None:
        self.s.start()
        client = self.s.attach()
        env = self.tmux_env(self.s.env)
        with Server.connect(self.s.socket).writer():
            self.invoke([str(self.entry)], ASK, env)
            self.assertIn(CLAUDE_OSC, client.read())

    def test_handoff_waits_for_submission(self) -> None:
        self.s.start()
        env = self.tmux_env(self.output)
        self.s.run("set", "-s", notify.ALERT_OWNER, "monitor")

        def attempt_handoff(*args, **kwargs) -> None:
            server = Server.connect(deadline=time.monotonic() + 0.1)
            with self.assertRaisesRegex(TmuxError, "report timeout"):
                alerts.configure(server, AlertAction.RESTORE_HOOKS, None, False)
            self.assertEqual(self.s.run("show", "-sqv", notify.ALERT_OWNER), "monitor")

        with patch.dict(os.environ, env), patch("sys.argv", ["hook"]), patch("sys.stdin") as stdin, \
                patch.object(notify, "emit") as emit, patch("monitor.report.submit", side_effect=attempt_handoff) as submit:
            stdin.buffer = io.BytesIO(json.dumps(ASK).encode())
            notify.main()
            emit.assert_not_called()
            submit.assert_called_once()
        alerts.configure(Server.connect(self.s.socket), AlertAction.RESTORE_HOOKS, None, False)
        self.assertFalse(self.s.run("show", "-sqv", notify.ALERT_OWNER))

    def test_silent_reporting_after_handoff(self) -> None:
        self.s.start()
        env = self.tmux_env(self.output)
        self.s.run("set", "-s", "@agent-monitor-alert-owner", "monitor")
        self.assertEqual(self.invoke([str(self.entry)], ASK, env), b"")
        self.assertEqual(json.loads(self.calls.read_text())[-1], "permission")
        self.s.cli("alerts", "restore-hooks")
        self.assertIn(b"terminalSequence", self.invoke([str(self.entry)], ASK, env))

    def test_direct_controlling_tty(self) -> None:
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        with subprocess.Popen(
            [str(self.entry)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=self.s.env, start_new_session=True, pass_fds=(slave,),
            preexec_fn=lambda: fcntl.ioctl(slave, termios.TIOCSCTTY, 0),
        ) as child:
            child.stdin.write(json.dumps(ASK).encode())
            child.stdin.flush()
            child.stdin.close()
            child.stdin = None
            # macOS can wait for the controlling tty to drain before allowing the child to exit.
            self.assertTrue(select.select([master], [], [], 3)[0])
            self.assertEqual(os.read(master, 4096), CLAUDE_OSC)
            self.assertEqual(child.communicate(timeout=3), (b"", b""))
            self.assertEqual(child.returncode, 0)
        self.assertEqual(json.loads(self.calls.read_text()), ["claude", "Notification", "", "", "permission"])
