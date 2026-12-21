from __future__ import annotations

import base64
from dataclasses import replace
import json
import unittest

from monitor.codec import decode, encode
from monitor.model import Absent, Evidence, Identity, Kind, PaneState, Phase, Unknown
from monitor.reduce import step

OWNER = Identity(Kind.CODEX, "a" * 32, 2, 2, "native")
IDLE = Evidence(Phase.IDLE, "prompt")
WORK = Evidence(Phase.WORKING, "progress")
WAIT = Evidence(Phase.WAITING, "permission")
GAP = Evidence(Phase.UNKNOWN, "unmatched")


def observe(
    state: PaneState | None, evidence: Evidence, now: float,
    viewed: bool = False, owner: Identity = OWNER,
) -> PaneState:
    updated = step(state, owner, evidence, now, viewed, 100 + now)
    assert updated is not None
    return updated


WORKING = observe(None, WORK, 0)
WAITING = observe(None, WAIT, 0)
PENDING = observe(WORKING, IDLE, 1)
DONE = observe(PENDING, IDLE, 1.5)


class Reduction(unittest.TestCase):
    def test_initial_sighting_and_confirmation(self) -> None:
        self.assertEqual(observe(None, IDLE, 0).mark, "")
        self.assertEqual(observe(None, GAP, 0).phase, Phase.UNKNOWN)
        self.assertEqual(WORKING.mark, "R")
        self.assertEqual(WAITING.mark, "W")
        self.assertEqual(PENDING.mark, "R")
        self.assertEqual(PENDING, observe(PENDING, IDLE, 1.49))
        self.assertEqual(DONE.mark, "D")
        self.assertEqual(DONE.since, 101.5)
        self.assertEqual(DONE, observe(DONE, IDLE, 20))
        self.assertFalse(DONE.armed)
        self.assertFalse(observe(DONE, IDLE, 2, viewed=True).unread)

    def test_blocker_survives_focus_with_original_age(self) -> None:
        blocked = observe(DONE, WAIT, 5)
        self.assertFalse(blocked.unread)
        updated = observe(blocked, replace(WAIT, rule="question"), 8, viewed=True)
        self.assertEqual(updated.since, 105)
        self.assertEqual(updated.mark, "W")
        self.assertEqual(updated.rule, "question")
        self.assertFalse(observe(DONE, WORK, 6).unread)
        self.assertEqual(observe(observe(updated, IDLE, 9), IDLE, 10).mark, "D")

    def test_view_latched_only_across_contiguous_ready_samples(self) -> None:
        for viewed_at in (1, 1.2, 1.5):
            state = WAITING
            for now in (1, 1.2, 1.5):
                state = observe(state, IDLE, now, viewed_at == now)
            self.assertFalse(state.unread)
        restart = observe(observe(WAITING, IDLE, 1, True), WORK, 1.1)
        self.assertIsNone(restart.ready)
        self.assertEqual(observe(observe(restart, IDLE, 2), IDLE, 3).mark, "D")

    def test_hold_expires_from_first_gap_and_never_arms_completion(self) -> None:
        for state in (WORKING, observe(WAITING, IDLE, 0)):
            gap = observe(state, GAP, 0)
            self.assertEqual(gap.mark, state.mark)
            self.assertFalse(gap.armed)
            self.assertIsNone(gap.ready)
            self.assertEqual(gap, observe(gap, GAP, 4.9))
            self.assertEqual(observe(gap, GAP, 5).phase, Phase.UNKNOWN)
            recovered = observe(gap, IDLE, 1)
            self.assertEqual(recovered.phase, Phase.IDLE)
            self.assertFalse(observe(recovered, IDLE, 2).unread)

    def test_suspension_and_unknown_hide_but_retain_unread(self) -> None:
        stopped = replace(OWNER, stopped=True)
        hidden = observe(DONE, WORK, 2, owner=stopped)
        self.assertEqual(hidden.phase, Phase.SUSPENDED)
        self.assertFalse(observe(observe(PENDING, IDLE, 2, owner=stopped), IDLE, 4).unread)
        self.assertIsNone(step(None, Unknown("hidden"), WORK, 0, False, 100))
        held = step(DONE, Unknown("hidden"), WORK, 2, False, 102)
        assert held
        self.assertEqual(held.mark, "D")
        expired = observe(held, GAP, 7)
        self.assertEqual(expired.phase, Phase.UNKNOWN)
        for state in (hidden, expired):
            self.assertEqual(state.mark, "")
            self.assertTrue(state.unread)
            self.assertEqual(observe(state, IDLE, 8).mark, "D")
            self.assertFalse(observe(state, GAP, 8, viewed=True).unread)

    def test_replacement_and_exit_reset_all_state(self) -> None:
        for prior in (PENDING, DONE, WAITING):
            old = replace(prior, generation=4, width=90, height=25)
            self.assertIsNone(step(old, Absent("exit"), IDLE, 2, False, 102))
            for new in (replace(OWNER, fingerprint="b" * 32), replace(OWNER, kind=Kind.CLAUDE)):
                self.assertEqual(observe(old, IDLE, 2, owner=new), observe(None, IDLE, 2, owner=new))


class Codec(unittest.TestCase):
    def test_round_trip_across_samples(self) -> None:
        for state in (PENDING, DONE, observe(DONE, GAP, 2), observe(WAITING, IDLE, 1, True)):
            state = replace(state, generation=2**64 - 1, width=100, height=32)
            token = encode(state)
            self.assertRegex(token, r"^[a-zA-Z0-9_-]{1,1024}$")
            self.assertEqual(decode(token), state)

    def test_corrupt_record_means_no_prior_state(self) -> None:
        valid = encode(PENDING)
        for token in ("", "v1_#{}", valid[:-2], "v2_" + valid[3:], valid * 4, valid + "="):
            self.assertIsNone(decode(token))
        for key, value in (
            ("phase", "dead"), ("kind", "A"), ("fingerprint", "hello"), ("armed", False),
            ("ready", True), ("generation", -1), ("width", 0.1), ("height", []),
            ("rule", "#{evil}"), ("since", float("inf")), ("source", "x" * 65),
            ("seen", "false"), ("unread", True), ("unknown", 1),
        ):
            with self.subTest(field=key):
                data = {**vars(PENDING), key: value}
                body = json.dumps(data, separators=(",", ":")).encode()
                token = "v1_" + base64.urlsafe_b64encode(body).decode().rstrip("=")
                self.assertIsNone(decode(token))
