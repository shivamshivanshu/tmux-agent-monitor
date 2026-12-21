from __future__ import annotations

import re
import secrets
import shlex
import time
from pathlib import Path

from .tmux import Server

CLI = str(Path(__file__).resolve().parents[1] / "bin/agent-monitor")
WATCH = "@am_watch::#{W:#{window_id}#{P:#{pane_id}-#{pane_current_command}-#{?#{@am_ignore},_,#{pane_output_generation}}|}}"
EVENTS = ("client-attached", "client-session-changed", "client-focus-in", "client-focus-out",
          "client-detached", "session-window-changed", "session-created", "session-closed",
          "window-pane-changed", "pane-mode-changed")


def callback(server: Server, args: str) -> str:
    executable = shlex.quote(CLI).replace("#", "##")
    return f"{executable} --server {server.pid} --epoch {server.epoch} {args}"


def interval(backend: str) -> int:
    return 10 if backend == "monitor" else 2


def stale_after(backend: str) -> int:
    return 2 * interval(backend) + 2


def dispatch(server: Server, monitor: bool = False) -> str:
    job = shlex.quote(callback(server, "scan event"))
    condition = "#{&&:" + server.guard + ",#{!:#{@am_queued}}}"
    if monitor:
        available = "#{||:#{!:#{@am_follow}},#{e|>=:#{T:@am_clock},#{@am_due}}}"
        condition = "#{&&:" + condition + "," + available + "}"
    commands = f"set -s @am_queued 1 ; run-shell -b -d 0.06 {job}"
    return f"if-shell -F '{condition}' {shlex.quote(commands)}"


def watch(server: Server, backend: str) -> None:
    if backend != "monitor":
        return
    sessions = server.call("list-sessions", "-F", "#{session_id} #{@am_watch}").splitlines()
    for line in sessions:
        session, _, current = line.partition(" ")
        if not current:
            server.publish(shlex.join(["set-hook", "-t", session, "-B", WATCH, dispatch(server, True)]))


def arm(server: Server, kind: str, delay: int) -> None:
    ticket = f"{int(time.monotonic()) + delay}_{secrets.token_hex(8)}"
    job = callback(server, f"scan {kind} {ticket}")
    guard = "#{&&:" + server.guard + ",#{==:#{@am_" + kind + "}," + ticket + "}}"
    command = f"if-shell -F '{guard}' {shlex.quote('run-shell -b ' + shlex.quote(job))}"
    due = [f"set -s @am_due {int(time.time()) + delay + 1}"] if kind == "follow" else []
    server.publish(f"set -s @am_{kind} {ticket}", *due,
                   shlex.join(["run-shell", "-bC", "-d", str(delay), command]))


def expired(ticket: str) -> bool:
    deadline, _, _ = ticket.partition("_")
    return not deadline.isdigit() or time.monotonic() > int(deadline) + 2


def fire(server: Server, trigger: str, ticket: str) -> None:
    from .scan import reconcile

    server.publish("if-shell -F '#{@agent-monitor-diagnostics}' 'set -sF @am_launches \"#{e|+:#{@am_launches},1}\"'")
    with server.writer():
        backend, periodic, follow, last, session_side, diagnostics = server.call(
            "display", "-p", "#{@am_backend}:#{@am_periodic}:#{@am_follow}:#{@am_last_scan}:#{@am_session_side}:#{@agent-monitor-diagnostics}"
        ).split(":")
        if trigger in ("periodic", "follow"):
            if not ticket or ticket != (periodic if trigger == "periodic" else follow):
                return
        if trigger == "follow" or (follow and expired(follow)):
            server.publish("set -su @am_follow")
            follow = ""
        if trigger == "periodic" or expired(periodic) or (not last and trigger == "manual"):
            if trigger != "bootstrap":
                trigger = "periodic"
            arm(server, "periodic", interval(backend))
        server.publish("set -su @am_queued")
        start = time.monotonic()
        if trigger != "follow":
            watch(server, backend)
        if session_side == "1":
            from . import sidebar
            sidebar.sync(server)
        stats = reconcile(server, trigger)
        if trigger in ("periodic", "bootstrap"):
            cleanup_clients(server)
        again = stats.pending or stats.deferred or stats.stale or trigger == "bootstrap"
        if again and not follow:
            arm(server, "follow", 1)
        if diagnostics == "on":
            counters = dict(scans=1, captures=stats.captures, candidates=stats.candidates,
                            stale=stats.stale, failures=stats.failures, deferred=stats.deferred,
                            elapsed_ms=round((time.monotonic() - start) * 1000))
            server.publish(*(f"set -sF @am_{k} '#{{e|+:#{{@am_{k}}},{v}}}'" for k, v in counters.items()))


def cleanup_clients(server: Server) -> None:
    from .inventory import clients

    active = {c.key for c in clients(server)}
    for line in server.call("show", "-s").splitlines():
        name = line.partition(" ")[0]
        match = re.fullmatch(r"@am_(?:origin|picker)_(\d+_\d+)", name)
        if match and match[1] not in active:
            server.publish("set -su " + name)
