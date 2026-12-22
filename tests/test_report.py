import base64
import json
import os
import sys
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from monitor import codec, inventory, reduce, report, scan
from monitor.model import (
    Event,
    Hint,
    Identity,
    Kind,
    PaneRef,
    WaitReason,
)
from monitor.picker import Item
from monitor.tmux import Server
from tests.support import ROOT, TmuxTest, eventually, hook_command

EPOCH = "1" * 24
OWNER = Identity(Kind.CODEX, "a" * 32, 2, 2, "native")
PROMPT = Hint(OWNER.fingerprint, OWNER.kind, 10**9, Event.PROMPT, "b" * 32, "c" * 32)
STOP = replace(PROMPT, event=Event.STOP, revision=2 * 10**9)


class Reports(unittest.TestCase):
    def test_hint_codec_and_replay(self) -> None:
        token = codec.encode_hint(PROMPT)
        self.assertEqual(report.pending(token, OWNER, None), PROMPT)
        for invalid in ("", token + "=", token[:20], token * 20, "v1_" + token[3:]):
            self.assertIsNone(codec.decode_hint(invalid))
        for owner in (replace(OWNER, fingerprint="e" * 32), replace(OWNER, kind=Kind.CLAUDE)):
            self.assertIsNone(report.pending(token, owner, None))
        state = reduce.step(None, OWNER, False, 1, PROMPT)
        self.assertIsNone(report.pending(token, OWNER, state))
        with patch.object(time, "monotonic_ns", return_value=100 * 10**9):
            self.assertEqual(report.pending(token, OWNER, None), PROMPT)
        with patch.object(time, "monotonic_ns", return_value=1):
            self.assertIsNone(report.pending(token, OWNER, None))
        for bad in (replace(PROMPT, reason=WaitReason.PERMISSION), replace(PROMPT, event=Event.NOTIFY),
                    replace(PROMPT, acknowledged=True), replace(STOP, previous_turn="bad"),
                    replace(PROMPT, event=Event.REQUEST), replace(PROMPT, kind=Kind.CLAUDE, event=Event.NOTIFY),
                    replace(PROMPT, event=Event.NOTIFY, reason=WaitReason.PERMISSION)):
            with self.assertRaises(ValueError):
                codec.encode_hint(bad)

    def test_terminal_fences_pending_and_published(self) -> None:
        for terminal in (Event.STOP, Event.INTERRUPT):
            for publish in (False, True):
                with self.subTest(terminal=terminal, publish=publish):
                    prompt = report.merge(None, None, PROMPT)
                    state = reduce.step(None, OWNER, False, 1, prompt) if publish else None
                    closed = report.merge(state, None if publish else prompt, replace(STOP, event=terminal))
                    done = reduce.step(state, OWNER, False, 2, closed)
                    self.assertEqual(done.mark, "D" if terminal == Event.STOP else "")
                    self.assertTrue(done.closed)
                    for event in (Event.PROMPT, Event.TOOL, Event.STOP, Event.INTERRUPT, Event.REQUEST):
                        late = replace(STOP, revision=3 * 10**9, event=event)
                        self.assertIsNone(report.merge(state, closed, late))
                        self.assertIsNone(report.merge(done, None, late))
                    fresh = replace(PROMPT, revision=3 * 10**9, turn="d" * 32)
                    self.assertTrue(report.merge(done, None, fresh).opened)
                    self.assertTrue(report.merge(state, closed, fresh).opened)

    def test_prompt_b_fences_stop_a_with_and_without_scan(self) -> None:
        second = replace(PROMPT, revision=2 * 10**9, turn="d" * 32)
        for publish_a in (False, True):
            for publish_b in (False, True):
                state = reduce.step(None, OWNER, False, 1, PROMPT) if publish_a else None
                pending = report.merge(state, None if publish_a else PROMPT, second)
                if publish_b:
                    state = reduce.step(state, OWNER, False, 2, pending)
                    pending = None
                for event in (Event.STOP, Event.TOOL, Event.REQUEST, Event.END):
                    self.assertIsNone(report.merge(state, pending, replace(STOP, event=event, revision=3 * 10**9)))
                    wrong_session = replace(second, event=event, revision=3 * 10**9, session="e" * 32)
                    self.assertIsNone(report.merge(state, pending, wrong_session))
                complete = report.merge(state, pending, replace(second, event=Event.STOP, revision=3 * 10**9))
                self.assertEqual(reduce.step(state, OWNER, False, 3, complete).mark, "D")

    def test_turnless_prompt_fences_previous_tag_until_new_turn_binds(self) -> None:
        second = replace(PROMPT, revision=2 * 10**9, turn="")
        for publish_a in (False, True):
            for publish_b in (False, True):
                with self.subTest(publish_a=publish_a, publish_b=publish_b):
                    prior = reduce.step(None, OWNER, False, 1, PROMPT) if publish_a else None
                    inbox = report.merge(prior, None if publish_a else PROMPT, second)
                    inbox = codec.decode_hint(codec.encode_hint(inbox))
                    if publish_b:
                        prior = codec.decode(codec.encode(reduce.step(prior, OWNER, False, 2, inbox)))
                        inbox = None
                    for event in (Event.STOP, Event.PROMPT, Event.TOOL, Event.REQUEST):
                        replay = replace(PROMPT, event=event, revision=3 * 10**9)
                        self.assertIsNone(report.merge(prior, inbox, replay))
                    tool = replace(PROMPT, event=Event.TOOL, revision=4 * 10**9, turn="d" * 32)
                    progress = report.merge(prior, inbox, tool)
                    self.assertEqual(progress.turn, tool.turn)
                    self.assertIsNone(report.merge(prior, progress, replace(PROMPT, revision=5 * 10**9)))
                    done = report.merge(prior, progress, replace(tool, event=Event.STOP, revision=6 * 10**9))
                    self.assertEqual(reduce.step(prior, OWNER, False, 6, done).mark, "D")
                    other = replace(PROMPT, session="e" * 32, revision=7 * 10**9)
                    fresh = report.merge(prior, inbox, other)
                    self.assertEqual((fresh.turn, fresh.previous_turn), (PROMPT.turn, ""))

    def test_pending_replay_and_partial_identity(self) -> None:
        prior = reduce.step(None, OWNER, False, 1, PROMPT)
        for turn in ("d" * 32, ""):
            second = replace(PROMPT, revision=2 * 10**9, turn=turn)
            pending = report.merge(prior, None, second)
            self.assertIsNone(report.merge(prior, pending, replace(PROMPT, revision=3 * 10**9)))
            self.assertIsNone(report.merge(prior, pending, replace(STOP, revision=3 * 10**9)))
        partial = replace(PROMPT, event=Event.TOOL, turn="")
        enriched = report.merge(None, partial, replace(STOP, event=Event.TOOL))
        self.assertEqual(enriched.turn, STOP.turn)
        self.assertIsNone(report.merge(None, enriched, replace(STOP, turn="e" * 32, revision=3 * 10**9)))

    def test_stop_ids_and_turnless_claude_replay(self) -> None:
        for kind in Kind:
            prompt = replace(PROMPT, kind=kind, turn="")
            stop = replace(STOP, kind=kind, turn="")
            self.assertIsNone(report.merge(None, None, stop))
            self.assertIsNone(report.merge(None, prompt, replace(stop, session="")))
            if kind == Kind.CODEX:
                self.assertIsNone(report.merge(None, prompt, stop))
                continue
            owner = replace(OWNER, kind=kind)
            state = reduce.step(None, owner, False, 1, prompt)
            for prior, pending in ((state, None), (None, prompt)):
                accepted = report.merge(prior, pending, stop)
                done = reduce.step(prior, owner, False, 2, accepted)
                self.assertEqual(done.mark, "D")
                replay = replace(stop, revision=4 * 10**9)
                self.assertIsNone(report.merge(done, None, replay))
                reopen = report.merge(done, None, replace(prompt, revision=3 * 10**9))
                self.assertIsNotNone(report.merge(done, reopen, replay))

    def test_turnless_interrupt_closes_every_open_phase_without_unread(self) -> None:
        for kind in Kind:
            owner = replace(OWNER, kind=kind)
            prompt = replace(PROMPT, kind=kind, turn="")
            ask = replace(prompt, event=Event.REQUEST, reason=WaitReason.QUESTION, revision=2 * 10**9)
            cancel = replace(prompt, event=Event.INTERRUPT, revision=3 * 10**9)
            working = reduce.step(None, owner, False, 1, prompt)
            waiting = reduce.step(working, owner, False, 2, report.merge(working, None, ask))
            for prior, inbox in ((working, None), (waiting, None), (working, ask)):
                with self.subTest(kind=kind, prior=prior.phase, inbox=inbox):
                    closed = report.merge(prior, inbox, cancel)
                    state = reduce.step(prior, owner, False, 3, closed)
                    self.assertEqual((state.mark, state.rule, state.closed), ("", "interrupt", True))
                    for event in (Event.TOOL, Event.NOTIFY, Event.STOP):
                        late = replace(cancel, event=event, revision=4 * 10**9)
                        self.assertIsNone(report.merge(state, None, late))
                        self.assertIsNone(report.merge(prior, closed, late))

    def test_reminder_keeps_the_first_reason_and_opens_a_wait_only_when_none_is_active(self) -> None:
        owner = replace(OWNER, kind=Kind.CLAUDE)
        prompt = replace(PROMPT, kind=Kind.CLAUDE, turn="")
        ask = replace(prompt, event=Event.REQUEST, reason=WaitReason.QUESTION, revision=2 * 10**9)
        remind = replace(prompt, event=Event.NOTIFY, reason=WaitReason.PERMISSION, revision=4 * 10**9)
        working = reduce.step(None, owner, False, 1, prompt)
        waiting = reduce.step(working, owner, False, 2, report.merge(working, None, ask))
        suspended = reduce.step(waiting, replace(owner, stopped=True), False, 3)
        for prior, inbox in ((waiting, None), (suspended, None), (working, ask)):
            self.assertIsNone(report.merge(prior, inbox, remind))
        self.assertEqual(report.merge(working, None, remind).rule, "permission")
        parallel_tool = report.merge(waiting, None, replace(prompt, event=Event.TOOL, revision=3 * 10**9))
        self.assertEqual(report.merge(waiting, parallel_tool, remind).rule, "permission")

    def test_session_end_releases_only_matching_session(self) -> None:
        end = replace(STOP, event=Event.END)
        self.assertIsNone(report.merge(None, None, end))
        self.assertIsNone(report.merge(None, PROMPT, replace(end, session="")))
        release = report.merge(None, PROMPT, end)
        state = reduce.step(None, OWNER, False, 2, release)
        self.assertEqual((state.mark, state.session, state.turn), ("", "", ""))
        self.assertIsNone(report.merge(state, None, replace(STOP, event=Event.TOOL, revision=3 * 10**9)))

    def test_stalled_tmux_and_missing_targets(self) -> None:
        with patch.dict(os.environ, {"TMUX": "/unused,1,0", "TMUX_PANE": "%0"}):
            with patch.object(Server, "cmd", [sys.executable, "-c", "import time; time.sleep(5)"]):
                start = time.monotonic()
                report.submit("codex", "Stop", "", "")
                self.assertLess(time.monotonic() - start, 0.25)
            with patch.object(Server, "connect", side_effect=AssertionError):
                for pane in ("", "0", "%x", "%0;"):
                    os.environ["TMUX_PANE"] = pane
                    report.submit("codex", "Stop", "", "")
                os.environ.update(TMUX_PANE="%0", TMUX="")
                report.submit("codex", "Stop", "", "")


AGENT = """\
import os, subprocess, sys
from pathlib import Path
if sys.argv[1:] == ["exec"]:
    subprocess.run([sys.executable, "-c", sys.stdin.read()], check=True)
else:
    print("fixture", flush=True)
    while True:
        command = input()
        args = [sys.executable, sys.argv[0], "exec"] if command.startswith("nested ") else [sys.executable, "-c", command]
        subprocess.run(args, input=command.removeprefix("nested "), text=True, check=True)
        Path(os.environ["TMUX_PANE"] + ".done").touch()
"""


def touch_before_lock(marker: Path) -> str:
    return ("import fcntl,pathlib; lock=fcntl.flock; "
            f"fcntl.flock=lambda *args: (pathlib.Path({str(marker)!r}).touch(), lock(*args)); ")


class Delivery(TmuxTest):
    def agent(self, kind: str = "codex", pane: str = "%0", *flags: str) -> None:
        script = self.s.home / kind
        script.write_text(AGENT)
        self.s.respawn_agent(pane, sys.executable, str(script), *flags, ready="fixture")

    def launch(self, event: str, pane: str = "%0", agent: str = "codex", prefix: str = "") -> Path:
        code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); from monitor.report import submit; "
                f"submit({agent!r}, {event!r}, 'private session', 'private turn')")
        return self.s.dispatch(pane, prefix + code)

    def send(self, event: str, pane: str = "%0", agent: str = "codex") -> None:
        eventually(self.launch(event, pane, agent).exists)

    def get(self, name: str, pane: str = "%0") -> str:
        return self.s.run("display", "-pt", pane, "#{@am_" + name + "}")

    def hook(self, kind: str, event: str, pane: str = "%0", *, detached: bool = False, **fields: str) -> None:
        plugin = ROOT / "plugins" / kind
        command = hook_command(kind, event)
        payload = {"hook_event_name": event, "session_id": "session", "turn_id": "turn", **fields}
        code = (f"import os, subprocess; env=dict(os.environ, CLAUDE_PLUGIN_ROOT={str(plugin)!r}, "
                f"TMUX_AGENT_MONITOR_DIR={str(ROOT)!r}); "
                f"subprocess.run(['sh','-c',{command!r}],input={json.dumps(payload).encode()!r},"
                f"env=env,check=True,start_new_session={detached})")
        eventually(self.s.dispatch(pane, code).exists)

    def test_installed_dispatch_with_and_without_tty_and_nested_metadata(self) -> None:
        self.s.run("set", "-s", "@am_epoch", EPOCH, ";", "set", "-s", "@am_queued", "1",
                   ";", "set", "-g", "@agent-monitor-resume", "manual")
        server = Server.connect(self.s.socket)
        def snapshot() -> tuple[str, ...]:
            return tuple(self.get(key) for key in ("inbox", "record", "chat_revision"))

        with server.writer():
            for agent in Kind:
                request = "Notification" if agent == Kind.CLAUDE else "PermissionRequest"
                fields = {"notification_type": "elicitation_dialog"} if agent == Kind.CLAUDE else {}
                for detached in (True, False):
                    with self.subTest(agent=agent, detached=detached):
                        self.agent(agent)
                        revision = self.get("chat_revision")
                        self.hook(agent, "SessionStart", detached=detached)
                        self.assertNotEqual(self.get("chat_revision"), revision)
                        self.assertFalse(self.get("inbox"))
                        self.hook(agent, "UserPromptSubmit", detached=detached)
                        scan.reconcile(server, "event")
                        self.assertEqual(self.get("mark"), "R")
                        self.hook(agent, request, detached=detached, **fields)
                        self.assertTrue(self.get("inbox"))
                        before = snapshot()
                        self.hook(agent, "UserPromptSubmit", agent_type="worker", turn_id="child")
                        self.hook(agent, request, subagent_id="worker", **fields)
                        self.hook(agent, "Stop", agent_id="child")
                        self.assertEqual(snapshot(), before)
                        scan.reconcile(server, "event")
                        self.assertEqual(self.get("mark"), "W")
                        self.hook(agent, "PostToolUse", detached=detached)
                        scan.reconcile(server, "event")
                        self.assertEqual(self.get("mark"), "R")
                        terminal = "Interrupt" if detached else "Stop"
                        self.hook(agent, terminal, detached=detached)
                        scan.reconcile(server, "event")
                        state = codec.decode(self.get("record"))
                        self.assertEqual(state.rule, terminal.lower())
                        self.assertEqual(state.mark, "" if detached else "D")

    def test_automatic_review_does_not_open_an_attention_episode(self) -> None:
        self.s.run("set", "-s", "@am_epoch", EPOCH, ";", "set", "-s", "@am_queued", "1")
        server = Server.connect(self.s.socket)
        self.agent("codex", "%0", "--approve-for-me", "--search")
        with server.writer():
            for event, turn, mark in [("UserPromptSubmit", "a", "R"), ("PermissionRequest", "a", "R"),
                                      ("Interrupt", "a", ""), ("UserPromptSubmit", "b", "R"),
                                      ("PermissionRequest", "b", "R"), ("PostToolUse", "b", "R"),
                                      ("Stop", "b", "D")]:
                self.hook("codex", event, detached=True, turn_id=turn)
                scan.reconcile(server, "event")
                self.assertEqual(self.get("mark"), mark, event)

    def test_claude_question_label_and_failed_tool_progress(self) -> None:
        self.s.run("set", "-s", "@am_epoch", EPOCH, ";", "set", "-s", "@am_queued", "1")
        server = Server.connect(self.s.socket)
        self.agent("claude")
        with server.writer():
            def rule_after(event: str, **fields: str) -> str:
                self.hook("claude", event, detached=True, turn_id="", **fields)
                scan.reconcile(server, "event")
                return codec.decode(self.get("record")).rule

            self.assertEqual(rule_after("UserPromptSubmit"), "userpromptsubmit")
            self.assertEqual(rule_after("PermissionRequest", tool_name="Bash"), "userpromptsubmit")
            self.assertEqual(rule_after("PermissionRequest", tool_name="AskUserQuestion"), "question")
            self.assertEqual(rule_after("Notification", notification_type="permission_prompt"), "question")
            self.assertEqual(rule_after("PostToolUse", tool_name="AskUserQuestion"), "posttooluse")
            self.assertEqual(rule_after("Notification", notification_type="permission_prompt"), "permission")
            self.assertEqual(rule_after("PostToolUseFailure", tool_name="Bash"), "posttooluse")
            self.assertEqual(self.get("mark"), "R")

    def test_untrusted_reports_and_contention(self) -> None:
        self.agent()
        self.send("Stop")
        self.assertFalse(self.get("inbox"))
        self.s.run("set", "-s", "@am_epoch", EPOCH)
        server = Server.connect(self.s.socket)
        with patch.dict(os.environ, TMUX=f"{server.socket},{server.pid},0", TMUX_PANE="%0"):
            report.submit("codex", "Stop", "session", "turn")
            self.assertFalse(self.get("inbox"))
            with server.writer(inbox=True):
                start = time.monotonic()
                report.submit("codex", "Stop", "session", "turn")
                self.assertLess(time.monotonic() - start, 0.25)
        self.send("Stop", agent="claude")
        eventually(self.launch("Stop", prefix="nested ").exists)
        self.assertFalse(self.get("inbox"))

    def test_detached_reports_survive_inbox_contention(self) -> None:
        self.s.run("split-window", "-d", "sleep 600", ";", "set", "-s", "@am_epoch", EPOCH,
                   ";", "set", "-s", "@am_queued", "1")
        server = Server.connect(self.s.socket)
        panes = ("%0", "%1")
        for pane in panes:
            self.agent(pane=pane)
        with server.writer():
            for event, mark in ((Event.PROMPT, "R"), (Event.STOP, "D")):
                with server.writer(inbox=True):
                    done = []
                    for pane in panes:
                        marker = self.s.home / f"{pane}-{event}"
                        prefix = "import os; os.setsid(); " + touch_before_lock(marker)
                        done.append(self.launch(event.value, pane, prefix=prefix))
                        eventually(marker.exists)
                    time.sleep(0.3)
                for path in done:
                    eventually(path.exists)
                scan.reconcile(server, "event")
                self.assertEqual([self.get("mark", pane) for pane in panes], [mark, mark])

    def test_targeted_read_requires_the_requested_pane(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        server = Server.connect(self.s.socket)
        self.assertEqual(inventory.read_pane(server, "%1"), inventory.read(server)[1])
        self.assertIsNone(inventory.read_pane(server, "%01"))
        self.s.run("kill-pane", "-t", "%1")
        self.assertIsNone(inventory.read_pane(server, "%1"))

    def test_two_panes_and_privacy(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.agent()
        self.agent("claude", "%1")
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        with server.writer():
            self.send("UserPromptSubmit")
            before = self.get("inbox")
            self.assertTrue(before)
            self.assertNotIn(b"private", base64.urlsafe_b64decode(before[3:] + "==="))
            self.hook("codex", "PermissionRequest", session_id="private session", turn_id="private turn")
            self.assertEqual(codec.decode_hint(self.get("inbox")).rule, "approval")
            self.hook("claude", "Notification", "%1", notification_type="permission_prompt")
        eventually(lambda: self.get("mark") == "W" and self.get("mark", "%1") == "W")
        self.assertEqual([Item(r, r.ref.aliases[0], "").status for r in inventory.rows(server)], ["WAIT", "WAIT"])

    def test_stop_visibility_and_disable(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.agent()
        self.agent("codex", "%1")
        self.s.attach()
        self.s.cli("install")
        self.send("Stop")
        self.send("Stop", "%1")
        eventually(lambda: self.get("mark", "%1") == "D")
        server = Server.connect(self.s.socket)
        self.assertTrue(codec.decode(self.get("record")).closed)
        self.assertEqual(self.get("mark"), "")
        with server.writer():
            self.send("PostToolUse")
            self.assertFalse(self.get("inbox"))
            self.hook("codex", "UserPromptSubmit", turn_id="new")
            self.assertTrue(self.get("inbox"))
        self.s.cli("disable")
        self.assertFalse(self.get("record"))
        self.assertFalse(self.get("inbox"))

    def test_new_arrival_during_commit_beats_cursor(self) -> None:
        self.s.run("split-window", "-d", "sleep 600")
        self.agent()
        self.s.run("set", "-s", "@am_epoch", EPOCH, ";", "set", "-s", "@am_cursor", "%1",
                   ";", "set", "-s", "@am_queued", "1", ";", "set", "-s", "@am_backend", "poll")
        server = Server.connect(self.s.socket)
        self.send("UserPromptSubmit")
        self.s.run("set", "-su", "@am_queued")
        parse = inventory.parse_panes
        calls = 0

        def overlap(output: str) -> list[PaneRef]:
            nonlocal calls
            refs = parse(output)
            calls += 1
            if calls == 2:
                marker = self.s.home / "competing"
                self.launch("Stop", prefix=touch_before_lock(marker))
                eventually(marker.exists)
            return refs

        with server.writer():
            with patch.object(inventory, "parse_panes", overlap):
                stats = scan.reconcile(server, "follow", budget=0)
            self.assertEqual(stats.deferred, 1)
            self.assertEqual(self.get("cursor"), "%1")
            self.assertEqual(self.get("mark"), "R")
            latest = codec.decode_hint(eventually(lambda: self.get("inbox")))
            self.assertEqual(latest.event, Event.STOP)
        eventually(lambda: self.get("mark") == "D" and not self.get("cursor"))
        self.assertFalse(self.get("inbox"))
        self.assertEqual(codec.decode(self.get("record")).revision, latest.revision)
        self.assertEqual(self.get("mark"), "D")
        self.assertFalse(self.get("cursor"))

    def test_old_inbox_cannot_follow_owner(self) -> None:
        self.agent()
        self.s.run("set", "-s", "@am_epoch", EPOCH, ";", "set", "-s", "@am_queued", "1")
        server = Server.connect(self.s.socket)
        with server.writer():
            self.send("Stop")
            self.assertTrue(self.get("inbox"))
            self.agent()
            scan.reconcile(server, "event")
            self.assertFalse(self.get("inbox"))
            self.assertFalse(self.get("mark"))
            self.send("UserPromptSubmit")
            scan.reconcile(server, "event")
            self.assertTrue(codec.decode(self.get("record")).revision)

    def test_reports_during_a_reload_arrive_under_the_new_epoch(self) -> None:
        self.agent()
        self.s.run("set", "-s", "@am_epoch", EPOCH, ";", "set", "-s", "@am_queued", "1")
        current = Server.connect(self.s.socket)
        reloading = replace(current, epoch="")
        for event, held in (("UserPromptSubmit", current), ("Stop", reloading)):
            with self.subTest(event=event):
                marker = self.s.home / f"waiting-{event}"
                if held is reloading:
                    self.s.run("set", "-su", "@am_epoch")
                with held.writer(inbox=held is current):
                    done = self.launch(event, prefix=touch_before_lock(marker))
                    eventually(marker.exists)
                    self.assertFalse(done.exists())
                    self.s.run("set", "-s", "@am_epoch", "2" * 24)
                eventually(done.exists)
                self.assertEqual(codec.decode_hint(self.get("inbox")).event, event)

    def test_report_with_the_monitor_off_writes_nothing(self) -> None:
        self.agent()
        start = time.monotonic()
        self.send("UserPromptSubmit")
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertFalse(self.get("inbox"))
