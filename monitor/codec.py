import base64
import hashlib
import json
import re

from .agents import AGENTS
from .model import Event, Hint, Kind, PaneState, Phase, WaitReason

UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
MAX_TOKEN = 1024
_VERSION = "v2_"
_NAME = re.compile(r"[a-z][a-z0-9_.-]{0,63}")


def _timestamp(value: object) -> bool:
    return (type(value) is float or type(value) is int) and 0 <= value < 2**63


def _metadata(item: PaneState | Hint) -> bool:
    return (
        isinstance(item.kind, Kind)
        and isinstance(item.fingerprint, str)
        and re.fullmatch("[0-9a-f]{32}", item.fingerprint) is not None
        and all(isinstance(key, str) and re.fullmatch("(?:[0-9a-f]{32})?", key)
                for key in (item.session, item.turn, item.previous_turn))
        and type(item.revision) is int and 0 <= item.revision < 2**63
    )


def _valid(state: PaneState) -> bool:
    return (
        _metadata(state)
        and isinstance(state.phase, Phase)
        and type(state.closed) is bool
        and (state.held is None or isinstance(state.held, Phase))
        and ((state.phase in (Phase.SUSPENDED, Phase.UNKNOWN)) == (state.held is not None))
        and ((state.held is None and state.held_rule == "") or (
            state.held in (Phase.IDLE, Phase.WORKING, Phase.WAITING)
            and isinstance(state.held_rule, str) and _NAME.fullmatch(state.held_rule) is not None))
        and all(isinstance(name, str) and _NAME.fullmatch(name)
                for name in (state.rule, state.source))
        and type(state.unread) is bool
        and _timestamp(state.since)
        and (not state.unread or (state.held or state.phase) == Phase.IDLE)
    )


def compact_json(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


def digest_id(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32] if value else ""


def session_digest(value: str) -> str:
    return digest_id(value.lower() if UUID.fullmatch(value) else value)


def _encode(data: dict) -> str:
    return _VERSION + base64.urlsafe_b64encode(compact_json(data)).decode().rstrip("=")


def _decode(token: str) -> dict:
    if len(token) > MAX_TOKEN or not token.startswith(_VERSION):
        raise ValueError("invalid token")
    body = token[len(_VERSION):]
    data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    data["kind"] = Kind(data["kind"])
    return data


def encode(state: PaneState) -> str:
    if not _valid(state):
        raise ValueError("invalid pane state")
    return _encode(vars(state))


def decode(token: str) -> PaneState | None:
    try:
        data = _decode(token)
        data["phase"] = Phase(data["phase"])
        if data.get("held") is not None:
            data["held"] = Phase(data["held"])
        state = PaneState(**data)
        return state if encode(state) == token else None
    except ValueError, TypeError, KeyError:
        return None


def encode_hint(hint: Hint) -> str:
    if not (_metadata(hint) and hint.revision and type(hint.opened) is bool
            and isinstance(hint.epoch, str) and re.fullmatch("[a-f0-9]{24}", hint.epoch)
            and isinstance(hint.event, Event)
            and type(hint.acknowledged) is bool
            and (not hint.acknowledged or hint.event == Event.STOP or hint.event.requests_attention)
            and (not hint.event.requests_attention
                 or hint.event == AGENTS[hint.kind].ATTENTION_EVENT)
            and (hint.event != Event.INTERRUPT or hint.kind == Kind.CODEX)
            and (hint.event != Event.STOP or (hint.session and (hint.turn or hint.kind == Kind.CLAUDE)))
            and (isinstance(hint.reason, WaitReason) and hint.reason in AGENTS[hint.kind].NOTIFICATION_TYPES.values()
                 if hint.event == Event.NOTIFY else hint.reason is None)):
        raise ValueError("invalid hint")
    data = vars(hint).copy()
    if hint.reason is None:
        del data["reason"]
    return _encode(data)


def decode_hint(token: str) -> Hint | None:
    try:
        data = _decode(token)
        data["event"] = Event(data["event"])
        if "reason" in data:
            data["reason"] = WaitReason(data["reason"])
        hint = Hint(**data)
        return hint if encode_hint(hint) == token else None
    except ValueError, TypeError, KeyError:
        return None
