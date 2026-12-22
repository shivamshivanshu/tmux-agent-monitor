from dataclasses import replace

from .model import Absent, Event, Evidence, Hint, Identity, PaneState, Phase, Unknown

REDRAW_SECONDS = 1.0
READY_SECONDS = 0.5
HOLD_SECONDS = 5.0
STOPPED = Evidence(Phase.SUSPENDED, "stopped", "process")


def consume(state: PaneState, hint: Hint, evidence: Evidence, viewed: bool, wall: float) -> PaneState | None:
    state = replace(state, revision=hint.revision)
    if hint.event == Event.SAMPLE:
        return state
    if hint.event == Event.END:
        return None
    phase = Phase.WAITING if hint.event == Event.NOTIFY else Phase.WORKING
    unread = False
    if hint.event == Event.STOP:
        if not (hint.session and hint.turn) and evidence.phase != Phase.IDLE:
            return state
        phase = Phase.IDLE
        unread = not (viewed or (state.seen and not hint.opened))
    return replace(state, phase=phase, source="hook", rule=hint.rule,
                   session=hint.session or state.session, turn=hint.turn if hint.opened else hint.turn or state.turn,
                   since=state.since if phase == state.phase and not hint.opened else wall,
                   ready=None, seen=False, unread=unread, closed=phase == Phase.IDLE,
                   redraw=hint.received + REDRAW_SECONDS, uncertain=None)


def step(
    prior: PaneState | None,
    identity: Identity | Unknown | Absent,
    evidence: Evidence,
    now: float,
    viewed: bool,
    wall: float,
    hint: Hint | None = None,
) -> PaneState | None:
    if isinstance(identity, Absent):
        return None
    if isinstance(identity, Unknown):
        if prior is None:
            return None
        evidence = Evidence(Phase.UNKNOWN, "unverified", "process")
        state = prior
    else:
        if prior and (prior.fingerprint, prior.kind) == (identity.fingerprint, identity.kind):
            state = prior
        else:
            prior = None
            state = PaneState(identity.fingerprint, identity.kind, Phase.UNKNOWN, False,
                              wall, "process", "new")
        if identity.stopped:
            evidence = STOPPED
        elif hint:
            updated = consume(state, hint, evidence, viewed, wall)
            if updated is None:
                return None
            state = updated

    phase = evidence.phase
    if state.redraw is not None:
        if now >= state.redraw or phase in (Phase.WAITING, Phase.SUSPENDED):
            state = replace(state, redraw=None)
        elif phase != Phase.UNKNOWN:
            return replace(state, unread=state.unread and not viewed, uncertain=None)

    unread = state.unread and not viewed
    if phase == Phase.UNKNOWN and state.phase not in (Phase.UNKNOWN, Phase.SUSPENDED):
        start = now if state.uncertain is None else state.uncertain
        if now - start < HOLD_SECONDS:
            return replace(state, unread=unread, uncertain=start,
                           ready=None, seen=False)

    if phase in (Phase.WORKING, Phase.WAITING):
        if state.closed:
            state = replace(state, closed=False, turn="")
        unread = False
    elif phase == Phase.IDLE and state.armed:
        ready = now if state.ready is None else state.ready
        seen = state.seen or viewed
        if now - ready < READY_SECONDS:
            return replace(state, ready=ready, seen=seen)
        unread = not seen
        state = replace(state, closed=True)

    since = state.since if phase == state.phase else wall
    if hint and prior and prior.phase == phase == Phase.WAITING:
        same_wait = (not hint.opened
                     and not (prior.session and hint.session and prior.session != hint.session)
                     and not (prior.turn and hint.turn and prior.turn != hint.turn))
        since = prior.since if same_wait else wall
    return replace(state, phase=phase, source=evidence.source, rule=evidence.rule,
                   since=since, unread=unread,
                   ready=None, seen=False, uncertain=None)
