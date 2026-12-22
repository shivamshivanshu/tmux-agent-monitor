import base64
import json
import re

from . import schedule, sidebar
from .tmux import Server, TmuxError

PREFIX_KEY = re.compile("[A-LN-Z]")


def setting(server: Server, name: str, default: str) -> str:
    return server.call("show", "-gqv", "@agent-monitor-" + name) or default


def _text(value: object) -> bool:
    return isinstance(value, str) and not re.search(r"[\x00\ud800-\udfff]", value)


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(map(_text, value))


def _pair(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(map(_text, value))


def _slot(name: str) -> bool:
    event, _, index = name.partition("[")
    slot = re.fullmatch(r"([0-9]{1,10})\]", index)
    return event in schedule.EVENTS + sidebar.EVENTS and slot is not None and int(slot[1]) < 2**32


def _valid(data: dict) -> bool:
    if not data:
        return True
    epoch = data.get("epoch")
    keys = data.get("keys")
    formats = data.get("formats")
    hooks = data.get("hooks", {})
    entry = data.get("resurrect", {})
    return (
        isinstance(epoch, str) and re.fullmatch("[a-f0-9]{24}", epoch) is not None
        and isinstance(keys, dict)
        and all(PREFIX_KEY.fullmatch(k) and _text(v) for k, v in keys.items())
        and isinstance(formats, dict)
        and all(k in ("window-status-format", "window-status-current-format", "status-right") and _pair(v)
                for k, v in formats.items())
        and isinstance(hooks, dict)
        and all(scope in ("-g", "-gw") and _strings(slots) and all(map(_slot, slots))
                for scope, slots in hooks.items())
        and _text(data.get("watch", ""))
        and isinstance(data.get("session_side", False), bool)
        and _strings(data.get("warnings", []))
        and isinstance(entry, dict) and (not entry or "path" in entry)
        and all(_pair(entry[k]) for k in ("path", "key", "restore", "manual", "hook") if k in entry)
    )


def manifest(server: Server) -> dict:
    value = server.call("show", "-sqv", "@am_install")
    if not value:
        return {}
    try:
        data = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
        if isinstance(data, dict) and _valid(data):
            return data
    except ValueError, RecursionError:
        pass
    raise TmuxError("invalid installation metadata")
