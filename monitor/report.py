import os
import re
import subprocess
import time
from dataclasses import replace

from . import codec, inventory, process, schedule
from .agents import AGENTS
from .model import Event, Hint, Identity, Kind, PaneState, Phase, Unknown, WaitReason
from .tmux import Server, TmuxError

CONNECT_BUDGET = 0.2
REPORT_BUDGET = 3.0


def pending(token: str, epoch: str, owner: Identity | Unknown, prior: PaneState | None) -> Hint | None:
    hint = codec.decode_hint(token)
    if not hint or hint.epoch != epoch or hint.revision > time.monotonic_ns():
        return None
    if isinstance(owner, Identity) and (hint.kind, hint.fingerprint) != (owner.kind, owner.fingerprint):
        return None
    if prior and prior.fingerprint == hint.fingerprint and hint.revision <= prior.revision:
        return None
    return hint


def merge(prior: PaneState | None, inbox: Hint | None, new: Hint) -> Hint | None:
    if prior and (prior.kind != new.kind or prior.fingerprint != new.fingerprint):
        prior = None
    active = inbox or prior
    if active and new.revision <= active.revision:
        return None
    session = active.session if active else ""
    turn = active.turn if active else ""
    previous_turn = active.previous_turn if active else ""
    different_session = bool(session and new.session and session != new.session)
    if not different_session and new.turn and new.turn == previous_turn:
        return None
    if new.event == Event.PROMPT:
        for previous in (inbox, prior):
            if previous and new.turn and new.turn == previous.turn and not (
                    previous.session and new.session and previous.session != new.session):
                return None
        return replace(new, opened=True, session=new.session or session,
                       previous_turn="" if different_session else turn or previous_turn)

    if different_session or (turn and new.turn and turn != new.turn):
        return None
    if new.event == Event.END:
        return replace(new, session="", turn="") if session and new.session == session else None
    if inbox:
        if inbox.event.closes_turn:
            return None
    elif prior and prior.closed:
        return None
    waiting = (inbox.event.requests_attention if inbox
               else prior is not None and (prior.held or prior.phase) == Phase.WAITING)
    if new.event == Event.NOTIFY and waiting:
        return None
    if new.event == Event.STOP:
        if not new.session:
            return None
        if not new.turn and not (AGENTS[new.kind].TURNLESS_STOP and session == new.session):
            return None
    # A prompt or progress between two waits starts a new episode even within one scan.
    resumed = new.event.requests_attention and inbox and inbox.event == Event.TOOL
    opened = bool(inbox and (inbox.opened or resumed))
    acknowledged = bool(inbox and inbox.acknowledged and inbox.event.requests_attention
                        and new.event.requests_attention)
    return replace(new, session=new.session or session, turn=new.turn or turn,
                   previous_turn=previous_turn, opened=opened, acknowledged=acknowledged)


def submit(agent: str, event: str, session_id: str | None, turn_id: str,
           reason: WaitReason | None = None, *, top_level: bool = True, revision: int | None = None) -> None:
    if revision is None:
        revision = time.monotonic_ns()
    received = time.time_ns()
    pane = os.getenv("TMUX_PANE", "")
    if not top_level or not re.fullmatch(r"%[0-9]+", pane) or not os.getenv("TMUX"):
        return
    try:
        kind = Kind(agent)
        capture_only = event == "SessionStart"
        action = Event.PROMPT if capture_only else Event(event)
        deadline = revision / 1_000_000_000 + REPORT_BUDGET
        server = Server.connect(deadline=min(deadline, time.monotonic() + CONNECT_BUDGET))
        if not server.epoch:
            return
        server = replace(server, deadline=deadline)
        initial = inventory.read_pane(server, pane)
        if not initial:
            return
        owner = process.reporter(initial, kind, server.timeout())
        if not owner:
            return
        with server.writer(inbox=True):
            ref = inventory.read_pane(server, pane)
            if not ref or ref.root != initial.root:
                return
            commands = []
            rejected = False
            if not capture_only and session_id is not None:
                prior = codec.decode(ref.record)
                inbox = pending(ref.inbox, server.epoch, owner, prior)
                new = Hint(server.epoch, owner.fingerprint, kind, revision, action,
                           codec.session_digest(session_id), codec.digest_id(turn_id), reason=reason)
                hint = merge(prior, inbox, new)
                if hint:
                    commands.append(f"set -p -t {pane} @am_inbox {codec.encode_hint(hint)}")
                    commands.append(schedule.dispatch(server))
                elif action == Event.PROMPT:
                    rejected = True
                elif action == Event.END:
                    active = inbox or prior
                    rejected = (active is not None and active.fingerprint == new.fingerprint
                                and active.session == new.session)
            previous = None
            if action in (Event.PROMPT, Event.END):
                from . import resume
                if rejected and codec.UUID.fullmatch(session_id or ""):
                    return
                previous = resume.previous_revision(server, pane, revision)
                if previous is not None:
                    # Fence a failed private write before publishing the status hint.
                    commands.insert(0, f"set -pt {pane} @am_chat_revision {revision}")
            if commands and owner == process.reporter(ref, kind, server.timeout()):
                server.call(*server.pane_write(ref, commands))
                if previous is not None:
                    resume.remember(server, ref, owner, revision, previous, received, event, session_id or "")
    except OSError, ValueError, IndexError, subprocess.SubprocessError, TmuxError:
        return
