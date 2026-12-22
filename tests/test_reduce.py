import base64
import json
import unittest
from dataclasses import replace

from monitor import codec, report
from monitor.codec import decode, encode
from monitor.model import (
    Absent,
    Event,
    Hint,
    Identity,
    Kind,
    Phase,
    Unknown,
    WaitReason,
)
from monitor.reduce import step

OWNER = Identity(Kind.CODEX, "a" * 32, 2, 2, "native")
PROMPT = Hint("1" * 24, OWNER.fingerprint, OWNER.kind, 1, Event.PROMPT, "b" * 32, "c" * 32)
WAIT = replace(PROMPT, event=Event.REQUEST, revision=2, reason=WaitReason.APPROVAL)
STOP = replace(PROMPT, event=Event.STOP, revision=3)
WORKING = step(None, OWNER, False, 100, PROMPT)
WAITING = step(WORKING, OWNER, False, 101, WAIT)
DONE = step(WAITING, OWNER, False, 102, STOP)


class Reduction(unittest.TestCase):
    def test_idle_until_event_and_completion_visibility(self) -> None:
        idle = step(None, OWNER, False, 100)
        self.assertEqual((idle.phase, idle.mark, idle.rule, idle.source), (Phase.IDLE, "", "no-hook", "process"))
        self.assertEqual(WORKING.mark, "R")
        self.assertEqual((WAITING.mark, WAITING.rule), ("W", "approval"))
        self.assertEqual(DONE.mark, "D")
        for state in (idle, WORKING, WAITING, DONE):
            self.assertEqual(state, step(state, OWNER, False, 1000))
        self.assertEqual(step(None, OWNER, False, 102, STOP), DONE)
        self.assertFalse(step(WORKING, OWNER, True, 102, STOP).unread)
        self.assertFalse(step(DONE, OWNER, True, 103).unread)

    def test_continuous_wait_and_coalesced_progress(self) -> None:
        again = replace(WAIT, revision=4)
        duplicate = report.merge(WAITING, None, again)
        self.assertEqual(step(WAITING, OWNER, True, 103, duplicate).since, WAITING.since)
        for event in (Event.TOOL, Event.PROMPT):
            turn = "d" * 32 if event == Event.PROMPT else WAIT.turn
            progress = report.merge(WAITING, None, replace(PROMPT, event=event, revision=3, turn=turn))
            pending = report.merge(WAITING, progress, replace(again, turn=turn))
            hint = codec.decode_hint(codec.encode_hint(pending))
            renewed = step(WAITING, OWNER, False, 103, hint)
            self.assertEqual((renewed.mark, renewed.since), ("W", 103))
            repeated = report.merge(WAITING, hint, replace(again, turn=turn, revision=5))
            self.assertEqual(step(WAITING, OWNER, False, 103, repeated).since, 103)

    def test_suspension_and_unknown_preserve_hidden_state_and_ack(self) -> None:
        stopped = replace(OWNER, stopped=True)
        unknown = Unknown("hidden")
        self.assertIsNone(step(None, unknown, False, 101))
        for prior in (WORKING, WAITING, DONE):
            for owner, phase in ((stopped, Phase.SUSPENDED), (unknown, Phase.UNKNOWN)):
                state = step(prior, owner, False, 103)
                self.assertEqual((state.phase, state.source, state.mark), (phase, "process", ""))
                self.assertEqual(state.unread, prior.unread)
                hidden = step(state, unknown, False, 1000)
                self.assertEqual(step(hidden, OWNER, False, 1001), prior)
                viewed = step(hidden, owner, True, 1002)
                self.assertFalse(step(viewed, OWNER, False, 1003).unread)

    def test_replacement_and_exit_reset_all_state(self) -> None:
        for prior in (WORKING, DONE, WAITING, step(DONE, Unknown("lost"), False, 102)):
            self.assertIsNone(step(prior, Absent("exit"), False, 102))
            for new in (replace(OWNER, fingerprint="b" * 32), replace(OWNER, kind=Kind.CLAUDE)):
                self.assertEqual(step(prior, new, False, 102), step(None, new, False, 102))


class Codec(unittest.TestCase):
    def test_round_trip_across_samples(self) -> None:
        for state in (WORKING, WAITING, DONE, step(DONE, Unknown("lost"), False, 102)):
            token = encode(state)
            self.assertRegex(token, r"^[a-zA-Z0-9_-]{1,1024}$")
            self.assertEqual(decode(token), state)

    def test_corrupt_record_means_no_prior_state(self) -> None:
        valid = encode(WORKING)
        for token in ("", "v1_a", "v1_#{}", valid[:-2], "v1_" + valid[3:], valid * 4, valid + "="):
            self.assertIsNone(decode(token))
        for key, value in (
            ("phase", "unknown"), ("phase", "suspended"), ("previous_turn", "bad"),
            ("phase", "dead"), ("kind", "A"), ("fingerprint", "hello"), ("armed", False),
            ("ready", True), ("generation", -1), ("width", 0.1), ("height", []),
            ("rule", "#{evil}"), ("since", float("inf")), ("source", "x" * 65),
            ("seen", "false"), ("unread", True), ("unknown", 1),
        ):
            with self.subTest(field=key):
                data = {**vars(WORKING), key: value}
                body = json.dumps(data, separators=(",", ":")).encode()
                token = "v2_" + base64.urlsafe_b64encode(body).decode().rstrip("=")
                self.assertIsNone(decode(token))
