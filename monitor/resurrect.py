from __future__ import annotations

import fcntl
import os
import re
import shlex
import signal
import subprocess
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from . import inventory, schedule, sidebar
from .tmux import Server, TmuxError

WRAPPER = Path(schedule.CLI).with_name("agent-monitor-resurrect")
MANUAL = shlex.quote(str(WRAPPER)).replace("#", "##")
OPTION = "@resurrect-save-script-path"
Registration = dict[str, list[str]]


def executable(path: Path) -> bool:
    return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)


def supported(script: Path) -> bool:
    return (script.parts[-3:] == ("tmux-resurrect", "scripts", "save.sh")
            and executable(script) and executable(WRAPPER) and not script.samefile(WRAPPER))


def binding(server: Server) -> str:
    keys = server.call("list-keys", "-T", "prefix")
    match = re.search(r"^bind-key +-T prefix +C-s +run-shell +(.+)$", keys, re.M)
    if match:
        try:
            command, = shlex.split(match[1])
            return command
        except ValueError:
            pass
    return ""


def registration(server: Server) -> Registration:
    script = server.call("show", "-gqv", OPTION)
    if not supported(Path(script)):
        return {}
    result = {"path": [script, str(WRAPPER)]}
    if binding(server) == script:
        result["key"] = [script, MANUAL]
    return result


def apply(server: Server, entry: Registration, *, undo: bool = False) -> None:
    before, after = (1, 0) if undo else (0, 1)
    path = entry["path"]
    if server.call("show", "-gqv", OPTION) == path[before]:
        server.publish(shlex.join(["set", "-g", OPTION, path[after]]))
    key = entry.get("key")
    if key and binding(server) == key[before]:
        server.publish(shlex.join(["bind-key", "-T", "prefix", "C-s", "run-shell", key[after]]))


def diagnose(server: Server, entry: Registration | None) -> list[str]:
    if not entry or not supported(Path(entry["path"][0])) or entry["path"][1] != str(WRAPPER):
        return ["save protection unavailable, check the wrapper and load tmux-resurrect before the monitor"]
    lines = []
    if server.call("show", "-gqv", OPTION) != str(WRAPPER):
        lines.append("continuum bypasses save protection, reload the monitor after tmux-resurrect")
    if "key" not in entry or binding(server) != entry["key"][1]:
        lines.append("prefix C-s bypasses save protection, check the manual save binding")
    return lines or ["save protection active for prefix C-s and continuum"]


def original(server: Server, quiet: bool) -> Path:
    from .install import manifest, setting

    data = manifest(server)
    entry = data.get("resurrect")
    if (not server.epoch or data.get("epoch") != server.epoch or not entry
            or setting(server, "resurrect", "off") != "on"):
        raise TmuxError("missing save registration")
    script, wrapper = entry["path"]
    expected = str(WRAPPER) if quiet else MANUAL
    current = server.call("show", "-gqv", OPTION) if quiet else binding(server)
    if (wrapper != str(WRAPPER) or not supported(Path(script)) or current != expected
            or (not quiet and entry.get("key") != [script, expected])):
        raise TmuxError("save registration changed")
    return Path(script)


def launches(server: Server) -> list[str]:
    pattern = "#{m:* --server " + str(server.pid) + " --epoch * panel * *,#{pane_start_command}}"
    return server.call("list-panes", "-a", "-f", pattern, "-F", "#{pane_id}").splitlines()


def panels(server: Server) -> list[tuple[sidebar.Launch, sidebar.Window]]:
    result = []
    for session, value in sidebar.entries(server):
        if value == "on":
            continue
        side = sidebar.Launch.parse(session, value)
        if not side or side.epoch != server.epoch or not side.pane:
            raise TmuxError("unverified panel")
        source = sidebar.window(server, side.pane, side)
        command = shlex.split(server.call("display", "-pt", side.pane, "#{pane_start_command}"))
        expected = [schedule.CLI, "--server", str(server.pid), "--epoch", side.epoch,
                    "panel", session[1:], side.nonce]
        if (not source or not source.isolated or source.session != session or command != expected
                or source.geometry.count("%") < 2):
            raise TmuxError("unsafe panel")
        result.append((side, source))
    if sorted(launches(server)) != sorted(side.pane for side, _ in result):
        raise TmuxError("unregistered panel")
    return result


@dataclass(frozen=True)
class Focus:
    client: str
    session: str
    window: str
    work: str
    panel: bool
    zoom: bool


def remember(server: Server, active: list[tuple[sidebar.Launch, sidebar.Window]]) -> list[Focus]:
    clients = inventory.clients(server)
    result = []
    for side, source in active:
        panel = source.selected == side.pane
        zoom = source.zoom == "1"
        if not panel and not zoom:
            continue
        work = source.last if panel else source.selected
        if not work or work == side.pane:
            raise TmuxError("missing work focus")
        for client in clients:
            if (client.session, client.window, client.pane) == (side.session, source.window, source.selected):
                result.append(Focus(client.key, side.session, source.window, work, panel, zoom))
    return result


def restore(server: Server, focus: list[Focus]) -> None:
    clients = {(c.key, c.session, c.window, c.pane) for c in inventory.clients(server)}
    entries = dict(sidebar.entries(server))
    for prior in focus:
        if (prior.client, prior.session, prior.window, prior.work) not in clients:
            continue
        side = sidebar.Launch.parse(prior.session, entries.get(prior.session, ""))
        if not side or not side.pane or side.epoch != server.epoch:
            continue
        source = sidebar.window(server, side.pane, side)
        if (not source or source.window != prior.window or source.session != prior.session
                or source.selected != prior.work or source.zoom == "1"):
            continue
        commands = [f"select-pane -t {side.pane}"] if prior.panel else []
        if prior.zoom:
            commands.append("resize-pane -Zt " + (side.pane if prior.panel else prior.work))
        server.publish(sidebar.guarded(side.pane, side.check(source), commands))


def run(script: Path, args: list[str], fd: int, timeout: float) -> int:
    child = subprocess.Popen([script, *args], pass_fds=(fd,), start_new_session=True)
    try:
        return child.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        raise TmuxError("save interrupted or timed out") from None


def recover(server: Server, fd: int, focus: list[Focus]) -> None:
    current = Server.connect(server.socket)
    if current.pid != server.pid:
        raise TmuxError("server changed during save")
    with current.writer():
        # A terminating spinner can briefly retain the inherited fd.
        fcntl.flock(fd, fcntl.LOCK_UN)
        if current.call("show", "-sqv", "@am_session_side") == "1":
            sidebar.sync(current, hidden_only=True)
            if focus and current.epoch == server.epoch:
                restore(current, focus)


def save(server: Server, args: list[str], timeout: float = 90) -> int:
    with ExitStack() as gate:
        with server.writer():
            fd = gate.enter_context(server.save_lock())
            script = original(server, bool(args))
            active = panels(server)
            focus = remember(server, active)
            gate.callback(recover, server, fd, focus)
            temporary = " ".join(f"{f.client}:{f.session}:{f.window}.{f.work}" for f in focus if f.panel)
            server.publish(shlex.join(["set", "-s", "@am_save_views", temporary]) if temporary
                           else "set -su @am_save_views")
            sidebar.cleanup(server, reload=True, panels=active)
            if launches(server) or any(value != "on" for _, value in sidebar.entries(server)):
                raise TmuxError("incomplete panel removal")
            if not server.current() or script != original(server, bool(args)):
                raise TmuxError("save registration changed")
        return run(script, args, fd, timeout)


def main(args: list[str]) -> int:
    if args not in ([], ["quiet"]):
        return 2
    try:
        return save(Server.connect(), args)
    except (OSError, TmuxError, ValueError, KeyError, TypeError):
        return 1
