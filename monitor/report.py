import os
import re
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass, replace

from . import codec, inventory, process, schedule
from .agents import AGENTS
from .model import Event, Hint, Identity, Kind, PaneState, Phase, Unknown, WaitReason
from .tmux import Server, StaleServer, TmuxError

CONNECT_BUDGET = 0.2
REPORT_BUDGET = 3.0


def pending(token: str, owner: Identity | Unknown, prior: PaneState | None) -> Hint | None:
    hint = codec.decode_hint(token)
    if not hint or hint.revision > time.monotonic_ns():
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


@dataclass(frozen=True)
class Report:
    pane: str
    kind: Kind
    event: Event
    session: str | None
    turn: str
    reason: WaitReason | None
    revision: int
    received: int


def connect(deadline: float) -> Server | None:
    """Return None when the monitor is off. A reload has no epoch until just before it releases the writer lock."""
    for _ in range(2):
        server = Server.connect(deadline=min(deadline, time.monotonic() + CONNECT_BUDGET))
        server = replace(server, deadline=deadline)
        if server.epoch:
            return server
        with suppress(StaleServer), server.writer():
            return None
    return None


def deliver(server: Server, report: Report) -> None:
    pane = report.pane
    initial = inventory.read_pane(server, pane)
    if not initial:
        return
    owner = process.reporter(initial, report.kind)
    if not owner:
        return
    records_chat = report.event in (Event.CAPTURE, Event.PROMPT, Event.END)
    if records_chat:
        # This import takes about 10 ms, so keep it outside the lock that all panes share.
        from . import resume
    with server.writer(inbox=True):
        ref = inventory.read_pane(server, pane)
        if not ref or ref.root != initial.root:
            return
        commands = []
        rejected = False
        if report.event != Event.CAPTURE and report.session is not None:
            prior = codec.decode(ref.record)
            inbox = pending(ref.inbox, owner, prior)
            new = Hint(owner.fingerprint, report.kind, report.revision, report.event,
                       codec.session_digest(report.session), codec.digest_id(report.turn), reason=report.reason)
            hint = merge(prior, inbox, new)
            if hint:
                commands.append(f"set -p -t {pane} @am_inbox {codec.encode_hint(hint)}")
                commands.append(schedule.dispatch(server))
            elif report.event == Event.PROMPT:
                rejected = True
            elif report.event == Event.END:
                active = inbox or prior
                rejected = (active is not None and active.fingerprint == new.fingerprint
                            and active.session == new.session)
        previous = None
        if records_chat:
            if rejected and codec.UUID.fullmatch(report.session or ""):
                return
            previous = resume.previous_revision(server, pane, report.revision)
            if previous is not None:
                # Fence a failed private write before publishing the status hint.
                commands.insert(0, f"set -pt {pane} @am_chat_revision {report.revision}")
        if commands and owner == process.reporter(ref, report.kind):
            server.call(*server.pane_write(ref, commands))
            if previous is not None:
                resume.remember(server, ref, owner, report.revision, previous, report.received, report.event,
                                report.session or "")


def submit(agent: str, event: str, session_id: str | None, turn_id: str,
           reason: WaitReason | None = None, *, top_level: bool = True, revision: int | None = None) -> None:
    if revision is None:
        revision = time.monotonic_ns()
    received = time.time_ns()
    pane = os.getenv("TMUX_PANE", "")
    if not top_level or not re.fullmatch(r"%[0-9]+", pane) or not os.getenv("TMUX"):
        return
    try:
        report = Report(pane, Kind(agent), Event(event), session_id, turn_id, reason, revision, received)
        deadline = revision / 1_000_000_000 + REPORT_BUDGET
        for _ in range(2):
            server = connect(deadline)
            if not server:
                return
            with suppress(StaleServer):
                return deliver(server, report)
    except OSError, ValueError, IndexError, subprocess.SubprocessError, TmuxError:
        return
