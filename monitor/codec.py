from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import fields

from .model import Event, Hint, Kind, PaneState, Phase, WaitReason

MAX_TOKEN = 1024
_VERSION = "v1_"
_HOOK_FIELDS = tuple(f for f in fields(PaneState) if f.name in ("session", "turn", "revision", "closed", "redraw"))
_NAME = re.compile(r"[a-z][a-z0-9_.-]{0,63}")


def _timestamp(value: object) -> bool:
    return type(value) in (float, int) and 0 <= value < 2**63


def _metadata(item: PaneState | Hint) -> bool:
    return (
        isinstance(item.kind, Kind)
        and isinstance(item.fingerprint, str)
        and re.fullmatch("[0-9a-f]{32}", item.fingerprint) is not None
        and all(isinstance(key, str) and re.fullmatch("(?:[0-9a-f]{32})?", key)
                for key in (item.session, item.turn))
        and type(item.revision) is int and 0 <= item.revision < 2**63
    )


def _valid(state: PaneState) -> bool:
    return (
        _metadata(state)
        and isinstance(state.phase, Phase)
        and type(state.closed) is bool
        and (state.redraw is None or _timestamp(state.redraw))
        and all(isinstance(name, str) and _NAME.fullmatch(name)
                for name in (state.rule, state.source))
        and all(type(flag) is bool for flag in (state.unread, state.seen))
        and all(type(size) is int and 0 <= size < 2**32 for size in (state.width, state.height))
        and (state.generation is None or
             (type(state.generation) is int and 0 <= state.generation < 2**64))
        and _timestamp(state.since)
        and (state.uncertain is None or _timestamp(state.uncertain))
        and (state.ready is None or (_timestamp(state.ready) and state.armed))
        and (not state.seen or state.ready is not None)
        and (not state.unread or state.phase not in (Phase.WORKING, Phase.WAITING))
    )


def compact_json(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode()


def digest_id(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32] if value else ""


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
    data = vars(state).copy()
    # Preserve the canonical encoding of pre-hook records.
    for field in _HOOK_FIELDS:
        if data[field.name] == field.default:
            del data[field.name]
    return _encode(data)


def decode(token: str) -> PaneState | None:
    try:
        data = _decode(token)
        data["phase"] = Phase(data["phase"])
        state = PaneState(**data)
        return state if encode(state) == token else None
    except (ValueError, TypeError, KeyError, binascii.Error):
        return None


def encode_hint(hint: Hint) -> str:
    if not (_metadata(hint) and hint.revision and type(hint.opened) is bool
            and isinstance(hint.epoch, str) and re.fullmatch("[a-f0-9]{24}", hint.epoch)
            and isinstance(hint.event, Event)
            and (hint.event != Event.NOTIFY or hint.kind == Kind.CLAUDE)
            and (hint.reason is None or (hint.event == Event.NOTIFY and isinstance(hint.reason, WaitReason)
                                        and hint.reason in (WaitReason.PERMISSION, WaitReason.QUESTION)))
            and hint.event != Event.REQUEST):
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
    except (ValueError, TypeError, KeyError, binascii.Error):
        return None
