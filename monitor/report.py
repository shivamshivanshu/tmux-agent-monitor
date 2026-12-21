from __future__ import annotations

import hashlib
import os
import re
import subprocess
import time
from dataclasses import replace

from . import codec, inventory, process, schedule
from .model import Event, Hint, Identity, Kind, PaneState, Phase, WaitReason
from .tmux import Server, TmuxError

BUDGET = 0.2
EXPIRY = 5.0


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32] if value else ""


def pending(token: str, epoch: str, owner: Identity, prior: PaneState | None, now: float) -> Hint | None:
    hint = codec.decode_hint(token)
    if (not hint or owner.stopped or hint.epoch != epoch or hint.kind != owner.kind
            or hint.fingerprint != owner.fingerprint or not 0 <= now - hint.received < EXPIRY
            or (prior and prior.fingerprint == owner.fingerprint and hint.revision <= prior.revision)):
        return None
    return hint


def merge(prior: PaneState | None, inbox: Hint | None, new: Hint) -> Hint | None:
    if prior and (prior.kind != new.kind or prior.fingerprint != new.fingerprint):
        prior = None
    if new.revision <= max(prior.revision if prior else 0, inbox.revision if inbox else 0):
        return None
    sample = None if inbox else replace(new, event=Event.SAMPLE, session="", turn="", reason=None)
    if new.event == Event.REQUEST:
        return sample

    if inbox and inbox.event == Event.SAMPLE:
        inbox = None
    active = inbox or prior
    session = active.session if active else ""
    turn = active.turn if active else ""
    if inbox and inbox.event == Event.STOP and prior:
        session = session or prior.session
        turn = turn or prior.turn
    different_session = bool(session and new.session and session != new.session)
    different_turn = bool(turn and new.turn and turn != new.turn)
    if new.event == Event.PROMPT:
        if not different_session and new.turn and turn == new.turn:
            return sample
        if prior and new.turn and new.turn == prior.turn and not (
                prior.session and new.session and prior.session != new.session):
            return sample
        if inbox and inbox.opened and not different_session and not new.turn:
            return None
        return replace(new, opened=True, session=new.session or session)

    if different_session or different_turn or (inbox and inbox.event == Event.END):
        return sample
    if new.event == Event.END:
        return new if session and new.session == session else sample
    if inbox and inbox.event == Event.STOP:
        if (new.event == Event.STOP and new.session and new.turn and not (inbox.session and inbox.turn)
                and prior and prior.phase in (Phase.WORKING, Phase.WAITING)):
            return new
        return None
    if prior and prior.closed and not (inbox and inbox.opened):
        return sample
    if new.event == Event.STOP and not (new.session and new.turn):
        if not inbox and prior and prior.phase in (Phase.WORKING, Phase.WAITING):
            return new
        return sample
    bound_session = new.session or session
    bound_turn = new.turn or turn
    enriched = (bound_session, bound_turn) != (session, turn)
    if inbox and new.event == inbox.event and new.reason == inbox.reason:
        return replace(inbox, session=bound_session, turn=bound_turn) if enriched else None
    if not enriched and not inbox and prior and prior.source == "hook" and prior.rule == new.rule:
        return sample
    return replace(new, session=bound_session, turn=bound_turn, opened=bool(inbox and inbox.opened))


def submit(agent: str, event: str, session_id: str | None, turn_id: str,
           reason: WaitReason | None = None, *, top_level: bool = True) -> None:
    revision = time.monotonic_ns()
    received = time.time_ns()
    pane = os.getenv("TMUX_PANE", "")
    if not re.fullmatch(r"%[0-9]+", pane) or not os.getenv("TMUX"):
        return
    try:
        kind = Kind(agent)
        capture_only = event == "SessionStart"
        action = Event.PROMPT if capture_only else Event(event)
        if (action == Event.SAMPLE or (action == Event.REQUEST and kind != Kind.CODEX)
                or (action == Event.NOTIFY and kind != Kind.CLAUDE)):
            return
        server = Server.connect(deadline=revision / 1_000_000_000 + BUDGET)
        if not server.epoch:
            return
        with server.writer(inbox=True):
            ref = inventory.read_pane(server, pane)
            if not ref:
                return
            owner = process.reporter(ref, kind, server.timeout())
            if not owner:
                return
            commands = []
            if not capture_only and session_id is not None:
                prior = codec.decode(ref.record)
                inbox = pending(ref.inbox, server.epoch, owner, prior, time.monotonic())
                new = Hint(server.epoch, owner.fingerprint, kind, revision, action,
                           digest(session_id), digest(turn_id), reason=reason)
                hint = merge(prior, inbox, new)
                if hint:
                    commands.append(f"set -p -t {pane} @am_inbox {codec.encode_hint(hint)}")
                commands.append(schedule.dispatch(server))
            previous = None
            if top_level and action in (Event.PROMPT, Event.END):
                from . import resume
                previous = resume.previous_revision(server, pane, revision)
                if previous is not None:
                    # Fence a failed private write before publishing the status hint.
                    commands.insert(0, f"set -pt {pane} @am_chat_revision {revision}")
            if commands and owner == process.reporter(ref, kind, server.timeout()):
                server.call(*server.pane_write(ref, commands))
                if previous is not None:
                    resume.remember(server, ref, owner, revision, previous, received, event, session_id or "")
    except (OSError, ValueError, IndexError, subprocess.SubprocessError, TmuxError):
        return
