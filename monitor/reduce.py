from dataclasses import replace

from .model import Absent, Event, Hint, Identity, PaneState, Phase, Unknown


def consume(state: PaneState, hint: Hint, viewed: bool, wall: float) -> PaneState:
    if hint.event in (Event.NOTIFY, Event.REQUEST):
        phase = Phase.WAITING
    elif hint.event in (Event.STOP, Event.INTERRUPT, Event.END):
        phase = Phase.IDLE
    else:
        phase = Phase.WORKING
    same = phase == state.phase and not hint.opened and phase != Phase.IDLE
    return replace(state, phase=phase, source="hook", rule=hint.rule,
                   revision=hint.revision, session=hint.session, turn=hint.turn, previous_turn=hint.previous_turn,
                   since=state.since if same else wall, closed=phase == Phase.IDLE,
                   unread=hint.event == Event.STOP and not (viewed or hint.acknowledged))


def step(prior: PaneState | None, owner: Identity | Unknown | Absent, viewed: bool, wall: float,
         hint: Hint | None = None) -> PaneState | None:
    if isinstance(owner, Absent):
        return None
    if isinstance(owner, Identity) and (
            not prior or (prior.fingerprint, prior.kind) != (owner.fingerprint, owner.kind)):
        prior = PaneState(owner.fingerprint, owner.kind, Phase.IDLE, False, wall, "process", "no-hook")
    if prior is None:
        return None
    state = replace(prior, unread=False) if viewed and prior.unread else prior
    if isinstance(owner, Unknown) or owner.stopped:
        phase = Phase.UNKNOWN if isinstance(owner, Unknown) else Phase.SUSPENDED
        return replace(state, phase=phase, source="process",
                       rule="unverified" if phase == Phase.UNKNOWN else "stopped",
                       held=state.held or state.phase, held_rule=state.held_rule or state.rule)
    if state.held:
        state = replace(state, phase=state.held, rule=state.held_rule,
                        source="hook" if state.revision else "process", held=None, held_rule="")
    return consume(state, hint, viewed, wall) if hint else state
