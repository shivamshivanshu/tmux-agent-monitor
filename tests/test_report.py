from __future__ import annotations

import base64
import json
import os
import shlex
import sys
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from monitor import codec, inventory, reduce, render, report, scan
from monitor.model import Event, Evidence, Hint, Identity, Kind, PaneRef, PaneState, Phase, WaitReason
from monitor.picker import Item
from monitor.tmux import Server
from tests.support import ROOT, TmuxTest, eventually

EPOCH = "1" * 24
OWNER = Identity(Kind.CODEX, "a" * 32, 2, 2, "native")
PROMPT = Hint(EPOCH, OWNER.fingerprint, OWNER.kind, 10**9, Event.PROMPT, "b" * 32, "c" * 32)
STOP = replace(PROMPT, event=Event.STOP, revision=2 * 10**9)
IDLE = Evidence(Phase.IDLE, "prompt")
WAIT = Evidence(Phase.WAITING, "permission")
WORK = Evidence(Phase.WORKING, "spinner")
GAP = Evidence(Phase.UNKNOWN, "blank")


def sample(prior: PaneState | None, screen: Evidence, now: float,
           hint: Hint | None = None, seen: bool = False) -> PaneState:
    state = reduce.step(prior, OWNER, screen, now, seen, 100 + now, hint)
    assert state
    return state


class Reports(unittest.TestCase):
    def test_notification_subtypes_and_replay(self) -> None:
        owner = replace(OWNER, kind=Kind.CLAUDE)
        legacy = replace(PROMPT, kind=owner.kind, event=Event.NOTIFY)
        old = {k: v for k, v in vars(legacy).items() if k != "reason"}
        self.assertEqual(codec.decode_hint(codec._encode(old)), legacy)
        permission = replace(legacy, reason=WaitReason.PERMISSION)
        question = replace(permission, reason=WaitReason.QUESTION, revision=2 * 10**9)
        self.assertEqual(codec.decode_hint(codec.encode_hint(question)), question)
        for bad in (replace(PROMPT, reason=WaitReason.PERMISSION), replace(legacy, reason=WaitReason.APPROVAL)):
            with self.assertRaises(ValueError):
                codec.encode_hint(bad)
        pending = report.merge(None, permission, question)
        self.assertEqual(pending, question)
        replay = replace(question, revision=24 * 10**8)
        self.assertIsNone(report.merge(None, pending, replay))
        state = reduce.step(None, owner, GAP, 1, False, 101, permission)
        self.assertEqual((state.mark, state.rule), ("W", "permission"))
        changed = reduce.step(state, owner, GAP, 2, False, 102, report.merge(state, None, question))
        self.assertEqual((changed.mark, changed.rule, changed.since), ("W", "question", 101))
        duplicate = report.merge(changed, None, replay)
        self.assertEqual(duplicate.event, Event.SAMPLE)
        repeated = reduce.step(changed, owner, GAP, 2.4, False, 102.4, duplicate)
        self.assertEqual((repeated.rule, repeated.redraw), ("question", changed.redraw))
        screen = Evidence(Phase.WAITING, "approval")
        live = reduce.step(None, owner, screen, 1, False, 101, permission)
        self.assertEqual((live.rule, live.source, live.redraw), ("approval", "screen", None))

    def test_codec_expiry_and_replay(self) -> None:
        token = codec.encode_hint(PROMPT)
        self.assertEqual(report.pending(token, EPOCH, OWNER, None, 1.1), PROMPT)
        with self.assertRaises(ValueError):
            codec.encode_hint(replace(PROMPT, event=Event.REQUEST))
        for invalid in ("", token + "=", token[:20], token * 20, "v1_#{}"):
            self.assertIsNone(codec.decode_hint(invalid))
        for now in (0.9, 6):
            self.assertIsNone(report.pending(token, EPOCH, OWNER, None, now))
        for owner in (replace(OWNER, fingerprint="e" * 32), replace(OWNER, stopped=True),
                      replace(OWNER, kind=Kind.CLAUDE)):
            self.assertIsNone(report.pending(token, EPOCH, owner, None, 1.1))
        self.assertIsNone(report.pending(token, "2" * 24, OWNER, None, 1.1))
        state = sample(None, GAP, 1, PROMPT)
        self.assertEqual(codec.decode(codec.encode(state)), state)
        self.assertIsNone(report.pending(token, EPOCH, OWNER, state, 1.1))

    def test_pending_prompt_survives_resamples_and_stop_fences_late_tools(self) -> None:
        prior = sample(None, IDLE, 2, STOP)
        prompt = replace(PROMPT, turn="f" * 32, revision=3 * 10**9)
        work = report.merge(prior, None, prompt)
        self.assertTrue(work.opened)
        for event in (Event.REQUEST, Event.PROMPT):
            self.assertIsNone(report.merge(prior, work, replace(prompt, event=event, revision=4 * 10**9)))
        self.assertIsNone(report.merge(prior, work, STOP))
        self.assertIsNone(report.merge(prior, work, replace(STOP, revision=4 * 10**9)))
        self.assertEqual(sample(prior, GAP, 3.1, work).mark, "R")
        stop = report.merge(prior, work, replace(prompt, event=Event.STOP, revision=4 * 10**9))
        self.assertTrue(stop.opened)
        late = replace(prompt, event=Event.TOOL, revision=5 * 10**9)
        self.assertIsNone(report.merge(prior, stop, late))
        done = sample(prior, GAP, 4.1, stop)
        self.assertEqual(done.mark, "D")
        self.assertEqual(report.merge(done, None, late).event, Event.SAMPLE)

    def test_terminal_identity_and_idle_corroboration(self) -> None:
        prior = sample(None, WORK, 1.1, PROMPT)
        for stale in (replace(STOP, session="a" * 32), replace(STOP, turn="d" * 32)):
            for event in (Event.END, Event.STOP, Event.TOOL):
                self.assertEqual(report.merge(prior, None, replace(stale, event=event)).event, Event.SAMPLE)
        end = replace(STOP, event=Event.END)
        self.assertEqual(report.merge(None, None, end).event, Event.SAMPLE)
        self.assertEqual(report.merge(prior, None, replace(end, session="")).event, Event.SAMPLE)
        self.assertIsNone(reduce.step(prior, OWNER, GAP, 2, False, 102, report.merge(prior, None, end)))
        for partial in (replace(STOP, turn=""), replace(STOP, session=""), replace(STOP, session="", turn="")):
            self.assertEqual(report.merge(None, None, partial).event, Event.SAMPLE)
            hint = report.merge(prior, None, partial)
            self.assertEqual(sample(prior, WORK, 2, hint).mark, "R")
            self.assertEqual(sample(prior, IDLE, 2, hint).mark, "D")

    def test_complete_stop_can_confirm_a_partial_pending_stop(self) -> None:
        prior = sample(None, WORK, 1.1, PROMPT)
        complete = replace(STOP, revision=3 * 10**9)
        for partial in (replace(STOP, turn=""), replace(STOP, session=""), replace(STOP, session="", turn="")):
            pending = report.merge(prior, None, partial)
            self.assertIsNone(report.merge(prior, pending, replace(complete, session="e" * 32)))
            self.assertIsNone(report.merge(prior, pending, replace(complete, turn="e" * 32)))
            self.assertEqual(report.merge(prior, pending, complete), complete)
            self.assertEqual(sample(prior, WORK, 3, complete).mark, "D")
            self.assertIsNone(report.merge(prior, complete, replace(complete, revision=4 * 10**9)))

    def test_partial_stop_preserves_bound_identity_for_session_end(self) -> None:
        prior = sample(None, WORK, 1.1, PROMPT)
        end = replace(STOP, event=Event.END, revision=3 * 10**9)
        for partial in (replace(STOP, turn=""), replace(STOP, session="")):
            with self.subTest(partial=partial):
                pending = report.merge(prior, None, partial)
                self.assertEqual(pending, partial)
                self.assertIsNone(report.merge(prior, pending, replace(end, turn="d" * 32)))
                release = report.merge(prior, pending, replace(end, turn=""))
                self.assertIsNone(reduce.step(prior, OWNER, GAP, 3, False, 103, release))

    def test_resample_allows_partial_stop_without_refreshing_duplicates(self) -> None:
        tool = replace(PROMPT, event=Event.TOOL)
        prior = sample(None, WORK, 1.1, tool)
        request = replace(tool, event=Event.REQUEST, revision=12 * 10**8)
        pending = report.merge(prior, None, request)
        self.assertEqual(pending.event, Event.SAMPLE)
        partial = replace(STOP, turn="", revision=15 * 10**8)
        self.assertIsNone(report.merge(prior, pending, replace(partial, revision=request.revision - 1)))
        self.assertIsNone(report.merge(prior, pending, replace(request, revision=partial.revision)))
        with self.subTest("duplicate tool"):
            self.assertIsNone(report.merge(prior, pending, replace(tool, revision=partial.revision)))
        hint = report.merge(prior, pending, partial)
        self.assertEqual(sample(prior, WORK, 1.5, hint).mark, "R")
        self.assertEqual(sample(prior, IDLE, 1.5, hint).mark, "D")

    def test_replayed_prompt_cannot_overwrite_a_newer_turn(self) -> None:
        prior = sample(None, WORK, 1.1, PROMPT)
        prompt = replace(PROMPT, turn="d" * 32, revision=2 * 10**9)
        pending = report.merge(prior, None, prompt)
        replay = replace(PROMPT, revision=3 * 10**9)
        self.assertIsNone(report.merge(prior, pending, replay))
        stop = replace(prompt, event=Event.STOP, revision=4 * 10**9)
        self.assertEqual(report.merge(prior, pending, stop), replace(stop, opened=True))
        unbound = report.merge(prior, None, replace(prompt, turn=""))
        self.assertIsNone(report.merge(prior, unbound, replay))
        self.assertEqual(report.merge(prior, unbound, stop), replace(stop, opened=True))
        for fresh in (replace(replay, turn="e" * 32), replace(replay, session="f" * 32)):
            self.assertEqual(report.merge(prior, pending, fresh), replace(fresh, opened=True))

    def test_same_event_can_bind_missing_identity_without_renewing_pending_hint(self) -> None:
        for event, kind, missing in ((Event.TOOL, Kind.CODEX, "turn"), (Event.NOTIFY, Kind.CLAUDE, "session")):
            owner = replace(OWNER, kind=kind)
            complete = replace(STOP, event=event, kind=kind)
            partial = replace(complete, revision=PROMPT.revision, **{missing: ""})
            stale = replace(STOP, kind=kind, revision=3 * 10**9, **{missing: "e" * 32})
            with self.subTest(event=event, pending=True):
                pending = replace(partial, opened=True)
                enriched = report.merge(None, pending, complete)
                self.assertEqual(enriched, replace(complete, revision=pending.revision, opened=True))
                self.assertIsNone(report.pending(codec.encode_hint(enriched), EPOCH, owner, None, 6))
                self.assertIsNone(report.merge(None, enriched, stale))
                self.assertIsNone(report.merge(None, enriched, complete))
            with self.subTest(event=event, pending=False):
                prior = reduce.step(None, owner, GAP, 1, False, 101, partial)
                enriched = report.merge(prior, None, complete)
                bound = reduce.step(prior, owner, GAP, 2, False, 102, enriched)
                self.assertEqual((bound.session, bound.turn), (complete.session, complete.turn))
                self.assertEqual(report.merge(bound, None, stale).event, Event.SAMPLE)
                duplicate = replace(complete, revision=stale.revision)
                self.assertEqual(report.merge(bound, None, duplicate).event, Event.SAMPLE)

    def test_first_stop_visibility_and_acknowledgement(self) -> None:
        self.assertEqual(sample(None, GAP, 2, STOP, True).mark, "")
        done = sample(None, GAP, 2, STOP)
        self.assertEqual(done.mark, "D")
        ack = sample(done, IDLE, 2.1, seen=True)
        self.assertFalse(ack.unread)
        ready = sample(sample(None, WORK, 0), IDLE, 1, seen=True)
        self.assertFalse(sample(ready, IDLE, 2, STOP).unread)
        completed = sample(ready, IDLE, 1.5)
        for prior in (ack, completed):
            repeat = report.merge(prior, None, replace(STOP, revision=3 * 10**9))
            self.assertFalse(sample(prior, IDLE, 3, repeat).unread)

    def test_redraw_and_unknown_limits(self) -> None:
        prior = sample(None, WORK, 2.8, STOP)
        self.assertEqual(prior.mark, "D")
        self.assertEqual(sample(prior, WORK, 2.99).mark, "D")
        self.assertEqual(sample(prior, WORK, 3).mark, "R")
        self.assertEqual(sample(prior, WAIT, 2.81).mark, "W")
        gap = sample(None, GAP, 1.2, PROMPT)
        self.assertTrue(gap.needs_followup)
        self.assertEqual(sample(gap, GAP, 6.1).mark, "R")
        self.assertEqual(sample(gap, GAP, 6.2).phase, Phase.UNKNOWN)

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


# Each scratch agent launches a separate reporter. Its tty stays on an unclassified frame.
AGENT = """\
import os, subprocess, sys
from pathlib import Path
if len(sys.argv) > 1:
    subprocess.run([sys.executable, "-c", sys.stdin.read()], check=True)
else:
    print("fixture", flush=True)
    while True:
        command = input()
        args = [sys.executable, sys.argv[0], "exec"] if command.startswith("nested ") else [sys.executable, "-c", command]
        subprocess.run(args, input=command.removeprefix("nested "), text=True, check=True)
        Path(os.environ["TMUX_PANE"] + ".done").touch()
"""


class Delivery(TmuxTest):
    def agent(self, kind: str = "codex", pane: str = "%0") -> None:
        script = self.s.home / kind
        script.write_text(AGENT)
        command = "cd \"$HOME\" && stty -echo && exec " + shlex.join([sys.executable, str(script)])
        self.s.run("respawn-pane", "-kt", pane, command)
        eventually(lambda: "fixture" in self.s.run("capture-pane", "-pt", pane))

    def launch(self, event: str, pane: str = "%0", agent: str = "codex", prefix: str = "") -> Path:
        done = self.s.home / (pane + ".done")
        done.unlink(missing_ok=True)
        code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); from monitor.report import submit; "
                f"submit({agent!r}, {event!r}, 'private session', 'private turn')")
        self.s.run("send-keys", "-t", pane, "-l", prefix + code)
        self.s.run("send-keys", "-t", pane, "Enter")
        return done

    def send(self, event: str, pane: str = "%0", agent: str = "codex") -> None:
        eventually(self.launch(event, pane, agent).exists)

    def get(self, name: str, pane: str = "%0") -> str:
        return self.s.run("display", "-pt", pane, "#{@am_" + name + "}")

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
            self.send("PermissionRequest")
            self.assertEqual(self.get("inbox"), before)
            self.send("Notification", "%1", "claude")
        eventually(lambda: self.get("mark") == "R" and self.get("mark", "%1") == "W")
        self.assertEqual([Item(r, r.ref.aliases[0], "").status for r in inventory.rows(server)], ["RUN", "WAIT"])
        for name in render.FORMATS:
            self.assertIn(render.COLORS["W"], self.s.run("display", "-p", "#{E:" + name + "}"))
        self.assertEqual([self.get(name) for name in "WRD"], ["1", "1", "0"])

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
                self.launch("Stop", prefix=(
                    "import fcntl,pathlib; lock=fcntl.flock; "
                    "fcntl.flock=lambda *args: (pathlib.Path('competing').touch(), lock(*args)); "
                ))
                eventually(marker.exists)
            return refs

        with server.writer():
            with patch.object(inventory, "parse_panes", overlap):
                stats = scan.reconcile(server, "follow", budget=0)
            self.assertEqual(stats.deferred, 1)
            self.assertEqual(self.get("cursor"), "%1")
            self.assertEqual(self.get("mark"), "R")
            eventually(lambda: self.get("inbox"))
            latest = codec.decode_hint(self.get("inbox"))
            self.assertEqual(latest.event, Event.STOP)
        eventually(lambda: self.get("D") == "1")
        self.assertFalse(self.get("inbox"))
        self.assertEqual(codec.decode(self.get("record")).revision, latest.revision)
        self.assertEqual(self.get("mark"), "D")
        self.assertEqual([self.get(name) for name in "WRD"], ["0", "0", "1"])
        self.assertFalse(self.get("cursor"))

    def test_old_inbox_cannot_follow_owner_or_epoch(self) -> None:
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
            self.send("Stop")
            self.assertTrue(self.get("inbox"))
        self.s.cli("install")
        self.assertFalse(self.get("inbox"))
        self.assertFalse(codec.decode(self.get("record")).revision)
