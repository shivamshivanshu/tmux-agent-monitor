"""Agent notification hooks. Only explicit input requests ring the terminal."""

import json
import os
import re
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass

from .agents import AGENTS
from .model import Event, Kind, WaitReason
from .tmux import Server, TmuxError, inherited

ALERT_OWNER = "@agent-monitor-alert-owner"
MAX_INPUT = 1 << 20
MAX_TOAST = 512
STATES = {"capture": ("SessionStart",), "busy": (Event.PROMPT, Event.TOOL), "done": (Event.STOP,),
          "interrupt": (Event.INTERRUPT,), "clear": (Event.END,)}


@dataclass(frozen=True)
class Hook:
    agent: str
    event: str
    session: str | None
    turn: str
    toast: str
    reason: WaitReason | None = None
    top_level: bool = True


def invalid_constant(_: str) -> None:
    raise ValueError("invalid JSON number")


def parse(argv: list[str], raw: bytes) -> Hook | None:
    agent = Kind.CLAUDE.value
    if argv[:1] == ["--agent"] and len(argv) >= 2:
        agent, argv = argv[1], argv[2:]
    if len(argv) > 1 or len(raw) > MAX_INPUT:
        return None
    try:
        adapter = AGENTS[Kind(agent)]
        data = json.loads(raw.decode(), parse_constant=invalid_constant)
    except ValueError, RecursionError:
        return None
    if not isinstance(data, dict) or data.get("agent", agent) != agent:
        return None
    event = data.get("hook_event_name", "")
    session = data.get("session_id", "")
    turn = data.get("turn_id", "")
    if not isinstance(event, str) or not isinstance(turn, str):
        return None
    if not isinstance(session, str):
        if event not in ("SessionStart", Event.END, Event.PROMPT):
            return None
        session = None
    reason = None
    if "notification_type" in data:
        subtype = data["notification_type"]
        if argv or not isinstance(subtype, str) or subtype not in adapter.NOTIFICATION_TYPES:
            return None
        reason = adapter.NOTIFICATION_TYPES[subtype]
    nested = any(data.get(key) for key in ("agent_id", "agent_type", "subagent_id"))
    if argv:
        if event not in STATES.get(argv[0], ()) or (event == Event.INTERRUPT and agent != Kind.CODEX):
            return None
        return Hook(agent, event, session, turn, "", top_level=not nested)

    cwd = data.get("cwd", "")
    message = data.get("message", "")
    if not isinstance(cwd, str) or not isinstance(message, str):
        return None
    if "hook_event_name" not in data:
        if not message:
            return None
    elif event != adapter.ATTENTION_EVENT or (adapter.NOTIFICATION_TYPES and reason is None):
        return None

    label = os.path.basename(cwd)
    title = agent.title() + (f" [{label}]" if label else "")
    text = f"{title}: {message or 'needs your attention'}"
    safe = "".join(ch for ch in text[:MAX_TOAST] if ch.isprintable())
    return Hook(agent, event, session, turn, f"\x1b]9;{safe}\x07", reason, top_level=not nested)


def terminal() -> str | None:
    if not os.environ.get("TMUX"):
        return "/dev/tty"
    socket, pid = inherited()
    pane = os.environ.get("TMUX_PANE", "")
    if not socket or not re.fullmatch(r"%[0-9]+", pane):
        return None
    server = Server(socket, pid, "", "")
    identity, _, path = server.call(
        "display-message", "-p", "-t", pane, "#{pid}:#{pane_id} #{client_tty}"
    ).partition(" ")
    if identity == f"{pid}:{pane}" and re.fullmatch(r"/dev/(pts/[0-9]+|tty[a-zA-Z0-9]+)", path):
        return path
    return None


def emit(toast: str) -> None:
    if os.environ.get("CLAUDE_NOTIFY_TOAST_VIA") == "hook-output":
        print(json.dumps({"terminalSequence": toast}), flush=True)
        return
    # Bypass captured stdout and tmux passthrough. Detached sessions have no target.
    try:
        path = terminal()
        if path:
            fd = os.open(path, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                if os.isatty(fd):
                    os.write(fd, toast.encode())
            finally:
                os.close(fd)
    except OSError, ValueError, TmuxError:
        pass


def main() -> None:
    revision = time.monotonic_ns()
    hook = parse(sys.argv[1:], sys.stdin.buffer.read(MAX_INPUT + 1))
    if hook is None:
        return
    with ExitStack() as locks:
        if hook.toast:
            try:
                if os.environ.get("TMUX"):
                    server = Server.connect(deadline=time.monotonic() + 1)
                    locks.enter_context(server.alert_lock(shared=True))
                    if not server.call("show", "-sqv", ALERT_OWNER):
                        emit(hook.toast)
                else:
                    emit(hook.toast)
            except TmuxError, OSError, ValueError:
                pass
        if hook.event:
            from .report import submit

            submit(hook.agent, hook.event, hook.session, hook.turn, hook.reason,
                   top_level=hook.top_level, revision=revision)
