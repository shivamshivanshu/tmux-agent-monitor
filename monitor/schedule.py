import os
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .tmux import Server

if TYPE_CHECKING:
    from .scan import GenerationCache

CLI = str(Path(__file__).resolve().parents[1] / "bin/agent-monitor")
WATCH = "@am_watch::#{W:#{window_id}#{P:#{pane_id}-#{pane_current_command}-#{?#{@am_ignore},_,#{pane_output_generation}}|}}"
SESSIONS = ("list-sessions", "-F", "#{session_id} #{@am_watch}")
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


def signal(epoch: str) -> str:
    return f"wait-for -S am-{epoch}"


def launch(server: Server) -> str:
    # tmux puts nonzero run-shell exits in the user's active pane.
    return shlex.join(["run-shell", "-b", callback(server, "worker") + " || :"])


def dispatch(server: Server, monitor: bool = False) -> str:
    condition = "#{&&:" + server.guard + ",#{!:#{@am_queued}}}"
    if monitor:
        available = "#{||:#{!:#{@am_follow}},#{e|>=:#{T:@am_clock},#{@am_due}}}"
        condition = "#{&&:" + condition + "," + available + "}"
    wake = shlex.join(["if-shell", "-F", "#{@am_periodic}", signal(server.epoch), launch(server)])
    commands = f"set -s @am_queued 1 ; {wake}"
    return f"if-shell -F '{condition}' {shlex.quote(commands)}"


def watch(server: Server, backend: str, sessions: list[str] | None = None) -> None:
    if backend != "monitor":
        return
    if sessions is None:
        sessions = server.call(*SESSIONS).splitlines()
    for line in sessions:
        session, _, current = line.partition(" ")
        if not current:
            server.publish(shlex.join(["set-hook", "-t", session, "-B", WATCH, dispatch(server, True)]))


def arm(server: Server, kind: str, delay: int) -> None:
    ticket = f"{int(time.monotonic()) + delay}_{secrets.token_hex(8)}"
    guard = "#{&&:" + server.guard + ",#{==:#{@am_" + kind + "}," + ticket + "}}"
    options = [f"set -s @am_{kind} {ticket}"]
    if kind == "periodic":
        # Acknowledge by replacing the ticket. Each retry arms the next one
        # before launching, even if the worker dies before it can rearm.
        request = "set -s @am_queued periodic ; " + signal(server.epoch)
        retry = "run-shell -bC -d 1 '#{@am_rescue}' ; " + request + " ; " + launch(server)
        rescue = shlex.join(["if-shell", "-F", guard, retry])
        options.append(shlex.join(["set", "-s", "@am_rescue", rescue]))
        wake = "run-shell -bC -d 0.4 '#{@am_rescue}' ; " + request
    else:
        options.append(f"set -s @am_due {int(time.time()) + delay + 1}")
        wake = f"set -su @am_follow ; {dispatch(server)}"
    server.publish(*options, f"run-shell -bC -d {delay} {{ if-shell -F '{guard}' {{ {wake} }} }}")


def expired(ticket: str) -> bool:
    deadline, _, _ = ticket.partition("_")
    return not deadline.isdigit() or time.monotonic() > int(deadline) + 2


def count_launch(server: Server) -> None:
    server.publish("if-shell -F '#{@agent-monitor-diagnostics}' 'set -sF @am_launches \"#{e|+:#{@am_launches},1}\"'")


def worker(server: Server) -> None:
    with server.worker():
        count_launch(server)
        server.publish(f"set -s @am_worker {os.getpid()}")
        cache: GenerationCache = {}
        fire(server, "bootstrap", "", cache=cache)
        idle = "#{&&:" + server.guard + ",#{!:#{@am_queued}}}"
        timeout = interval(server.call("show", "-sqv", "@am_backend")) + 2
        while True:
            try:
                subprocess.run([*server.cmd, "if-shell", "-F", idle, f"wait-for am-{server.epoch}"],
                               check=True, timeout=timeout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                pass
            except subprocess.CalledProcessError:
                return
            time.sleep(0.06)
            fire(server, "wake", "", cache=cache)


def fire(server: Server, trigger: str, ticket: str, *, cache: GenerationCache | None = None) -> None:
    from .scan import reconcile

    if trigger not in ("bootstrap", "wake"):
        count_launch(server)
    with server.writer():
        drain = (";", "if-shell", "-F", server.guard, "set -su @am_queued") if trigger in ("bootstrap", "wake") else ()
        state, *sessions = server.call(
            "display", "-p", "#{@am_backend}:#{@am_periodic}:#{@am_follow}:#{@am_last_scan}:"
            "#{@am_session_side}:#{@agent-monitor-diagnostics}:#{@am_queued}:#{==:#{@am_wezterm_enabled},1}:"
            "#{?#{@am_alerts},1,0}",
            *drain, ";", *SESSIONS
        ).splitlines()
        backend, periodic, follow, last, session_side, diagnostics, queued, wezterm, alerts = state.split(":")
        if trigger == "wake":
            if not queued and not expired(periodic):
                return
            trigger = "event"
        if trigger in ("periodic", "follow"):
            if not ticket or ticket != (periodic if trigger == "periodic" else follow):
                return
        if trigger == "follow" or (follow and expired(follow)):
            server.publish("set -su @am_follow")
            follow = ""
        tick = trigger == "periodic" or queued == "periodic" or expired(periodic)
        if tick or (not last and trigger == "manual"):
            if trigger != "bootstrap":
                trigger = "periodic"
            arm(server, "periodic", interval(backend))
        # With exit-empty off the timer must survive, but list-panes has no target.
        if not sessions:
            if cache is not None:
                cache.clear()
            return
        start = time.monotonic()
        if trigger != "follow":
            watch(server, backend, sessions)
        temporary = None
        if session_side == "1":
            from . import sidebar
            temporary = sidebar.sync(server)
        stats = reconcile(server, trigger, temporary=temporary, cache=cache)
        if trigger in ("periodic", "bootstrap"):
            cleanup_clients(server)
        again = stats.pending or stats.deferred or stats.stale or trigger == "bootstrap"
        if wezterm == "1":
            from .wezterm import publish
            publish(server, 10 // interval(backend) if tick else 0)
            if alerts == "1":
                from .alerts import poll
                again |= poll(server, full=trigger in ("manual", "periodic", "bootstrap"))
        if again and not follow:
            arm(server, "follow", 1)
        if diagnostics == "on":
            counters = dict(scans=1, captures=stats.captures, candidates=stats.candidates,
                            stale=stats.stale, failures=stats.failures, deferred=stats.deferred,
                            elapsed_ms=round((time.monotonic() - start) * 1000))
            server.publish(*(f"set -sF @am_{k} '#{{e|+:#{{@am_{k}}},{v}}}'" for k, v in counters.items()))


def cleanup_clients(server: Server) -> None:
    from .inventory import CLIENTS, parse_clients

    output = server.call("show", "-s", ";", "display", "-p", "clients", ";", *CLIENTS)
    options, viewers = output.rsplit("\nclients", 1)
    active = {c.key for c in parse_clients(viewers)}
    for line in options.splitlines():
        name = line.partition(" ")[0]
        match = re.fullmatch(r"@am_(?:origin|picker)_(\d+_\d+)", name)
        if match and match[1] not in active:
            server.publish("set -su " + name)
