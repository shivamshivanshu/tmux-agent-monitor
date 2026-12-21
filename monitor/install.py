from __future__ import annotations

import base64
import importlib.util
import json
import re
import secrets
import shlex
import time
from dataclasses import replace

from . import codec, inventory, render, resume, resurrect, schedule, sidebar
from .tmux import Server, TmuxError

KEYS = dict(attention="A", side="B", picker="G", next="J", previous="K", peek="V", back="Q", label="N")
COUNTERS = "launches scans captures candidates stale failures deferred elapsed_ms".split()


def setting(server: Server, name: str, default: str) -> str:
    return server.call("show", "-gqv", "@agent-monitor-" + name) or default


def side_settings(server: Server, warnings: list[str], session_side: bool) -> sidebar.Settings:
    defaults = sidebar.Settings()

    def configured(name: str, default: str) -> str:
        option = "@agent-monitor-" + name
        value = server.call("show", "-gqv", option)
        return value if value or server.call("show", "-gq", option) else default

    def width(name: str, default: int, maximum: int) -> int:
        value = configured(name, str(default)).lstrip("0")
        if re.fullmatch(r"[0-9]{2,3}", value) and 20 <= int(value) <= maximum:
            return int(value)
        warnings.append(f"invalid @agent-monitor-{name}, using {default}")
        return default

    try:
        position = sidebar.Position(configured("side-position", defaults.position.value))
    except ValueError:
        position = defaults.position
        warnings.append(f"invalid @agent-monitor-side-position, using {position.value}")
    if not session_side:
        return sidebar.Settings(position=position)

    start = configured("side-start", defaults.start)
    if start not in ("on", "off"):
        warnings.append(f"invalid @agent-monitor-side-start, using {defaults.start}")
        start = defaults.start
    return sidebar.Settings(width("side-width", defaults.width, 120),
                            width("min-work-width", defaults.min_work, 500), start, position)


def manifest(server: Server) -> dict:
    value = server.call("show", "-sqv", "@am_install")
    if not value:
        return {}
    try:
        return json.loads(base64.urlsafe_b64decode(value))
    except (ValueError, TypeError):
        raise TmuxError("invalid installation metadata") from None


def bindings(server: Server) -> dict[str, str]:
    keys = server.call("list-keys", "-T", "prefix")
    return dict(re.findall(r"^bind-key\s+(?:-r\s+)?-T prefix\s+([A-Z])\s+(.+)$", keys, re.M))


def key_command(server: Server, action: str, session_side: bool, position: sidebar.Position) -> list[str]:
    args = {"side": "picker side", "picker": "picker wide"}.get(action, action)
    if action in ("attention", "next", "previous"):
        args = "jump " + action
    if action == "side" and session_side:
        args = "toggle"
    client = " --client #{q:client_name} --source #{client_pid}_#{client_created}:#{q:session_id}:#{window_id}:#{pane_id}"
    job = schedule.callback(server, args + client)
    if action in ("attention", "next", "previous", "back") or args == "toggle":
        return ["run-shell", "-b", job]
    x = "0" if position == sidebar.Position.LEFT else "#{client_width}"
    size = ["-x", x, "-y", "0", "-w", "34", "-h", "100%"] if action == "side" else ["-w", "80%", "-h", "80%"]
    popup = ["display-popup", "-E", *size, schedule.CLI.replace("#", "##"),
             "--server", str(server.pid), "--epoch", server.epoch, *args.split(),
             "--client", "#{client_name}", "--source",
             "#{client_pid}_#{client_created}:#{session_id}:#{window_id}:#{pane_id}"]
    return ["run-shell", "-C", shlex.join(popup)]


def get_format(server: Server, name: str) -> str:
    return server.call("show", "-gv" if name == "status-right" else "-gwv", name)


def put_format(server: Server, name: str, value: str) -> None:
    scope = "-g" if name == "status-right" else "-gw"
    server.publish(shlex.join(["set", scope, name, value]))


def save(server: Server, data: dict) -> None:
    token = base64.urlsafe_b64encode(codec.compact_json(data)).decode()
    server.publish("set -s @am_install " + token)


def owned_hooks(server: Server, slots: dict[str, list[str]], epoch: str) -> list[tuple[str, str]]:
    hooks = []
    for scope, names in slots.items():
        installed = server.call("show-hooks", scope).splitlines()
        for name in names:
            if any(line.startswith(name + " ") and epoch in line for line in installed):
                hooks.append((scope, name))
    return hooks


def unhook(server: Server, data: dict, sessions: list[str]) -> None:
    for scope, name in owned_hooks(server, data.get("hooks", {}), data["epoch"]):
        server.publish(shlex.join(["set-hook", scope + "u", name]))
    expected = data.get("watch") or schedule.dispatch(replace(server, epoch=data["epoch"]), True)
    for line in sessions:
        sid, _, command = line.partition(" ")
        if command == expected:
            server.publish(f"set-hook -u -t '{sid}' -B @am_watch", f"set -u -t '{sid}' @am_watch")


def clean(server: Server, reload: bool, session_side: bool = False) -> None:
    data = manifest(server)
    had_epoch = bool(server.epoch)
    if data.get("session_side"):
        sidebar.cleanup(server, reload and session_side)
    if data.get("resurrect"):
        resurrect.apply(server, data["resurrect"], undo=True)
    if had_epoch:
        from .wezterm import clear
        clear(server)
    epoch = server.epoch or data.get("epoch", "")
    commands = ["set -su @am_epoch"]
    if re.fullmatch("[a-f0-9]{24}", epoch):
        commands.append(schedule.signal(epoch))
    server.publish(*commands)
    server = replace(server, epoch="")
    if not server.current():
        raise TmuxError("server changed during cleanup")
    sessions = server.call(*schedule.SESSIONS).splitlines()
    if data:
        unhook(server, data, sessions)
        bound = bindings(server)
        for key, fingerprint in data["keys"].items():
            current = bound.get(key)
            if current and (current == fingerprint or (not fingerprint and data["epoch"] in current)):
                server.publish(shlex.join(["unbind", "-T", "prefix", key]))
        for name, (before, after) in data["formats"].items():
            value = get_format(server, name)
            if value == after:
                put_format(server, name, before)
            elif name == "status-right" and value.startswith(render.summary()):
                put_format(server, name, value.removeprefix(render.summary()))
            elif name != "status-right" and value.endswith(render.strip()):
                put_format(server, name, value.removesuffix(render.strip()))
    # TPM can load before the first pane, and persistent servers can lose the last one.
    for ref in inventory.read(server) if sessions and (had_epoch or not reload) else ():
        if not reload:
            server.publish(*(f"set -pu -t {ref.pane} @am_{key}"
                             for key in ("record", "mark", "ignore", "label", "inbox", "chat_revision", "launch")))
        else:
            if ref.inbox:
                server.publish(f"set -pu -t {ref.pane} @am_inbox")
            state = codec.decode(ref.record)
            if state and state.revision:
                token = codec.encode(replace(state, revision=0, redraw=None))
                server.publish(f"set -p -t {ref.pane} @am_record {token}")
    owned = {"@am_" + k for k in [*COUNTERS, "backend", "follow", "periodic", "queued", "rescue", "worker",
                                   "restoring", "session_side", "side_config", "cursor", "clock", "due", "last_scan", "W", "D", "R"]}
    if not reload or not session_side:
        owned.add("@am_save_views")
    if not reload:
        owned.add("@am_resumed")
    options = (line.partition(" ")[0] for line in server.call("show", "-s").splitlines())
    owned.update(("@am_scan_clean", "@am_wezterm", "@am_wezterm_enabled"))
    names = [name for name in options if name in owned or re.fullmatch(r"@am_(origin|picker)_\d+_\d+", name)]
    if names:
        server.publish(*(f"set -su {name}" for name in names))
    server.publish("set -su @am_install")


def install(original: Server) -> None:
    with original.writer():
        session_side = setting(original, "side-mode", "popup") == "session"
        clean(original, reload=True, session_side=session_side)
        server = replace(original, epoch=secrets.token_hex(12))
        monitor = ("-B" in server.call("list-commands", "set-hook")
                   and server.call("display", "-p", "#{pane_output_generation}").isdigit())
        backend = "monitor" if monitor else "poll"
        before = {k: get_format(server, k) for k in (*render.FORMATS, "status-right")}
        formats, warnings = render.decorate(before, setting(server, "style", "auto"),
                                            setting(server, "summary", "on") != "off")
        side = side_settings(server, warnings, session_side)
        bound = bindings(server)
        keys = {}
        ui = importlib.util.find_spec("curses") and importlib.util.find_spec("_curses")
        if not ui:
            warnings.append("install Python curses for picker, peek and labels")
        for action, default in KEYS.items():
            key = setting(server, "key-" + action, default)
            if key == "none" or (not ui and action in ("side", "picker", "peek", "label")):
                continue
            if not re.fullmatch("[A-LN-Z]", key) or key in keys or key in bound:
                warnings.append("skipped key for " + action)
            else:
                keys[key] = action

        hooks = {}
        for scope in ("-g", "-gw"):
            existing = server.call("show-hooks", scope)
            hooks[scope] = []
            for event in schedule.EVENTS + (sidebar.EVENTS if session_side else ()):
                if not re.search("^" + event + r"(?:\[|$)", existing, re.M):
                    continue
                index = 7941
                while f"{event}[{index}]" in existing:
                    index += 1
                hooks[scope].append(f"{event}[{index}]")
        data = dict(epoch=server.epoch, hooks=hooks, session_side=session_side, keys=dict.fromkeys(keys, ""),
                    watch=schedule.dispatch(server, True),
                    formats={k: [before[k], v] for k, v in formats.items()}, warnings=warnings)
        if setting(original, "resurrect", "off") == "on":
            data["resurrect"] = resurrect.registration(original)
        inactive = replace(original, epoch="")
        save(inactive, data)
        inactive.publish(f"set -s @am_epoch {server.epoch}", f"set -s @am_backend {backend}",
                         "set -s @am_clock '%s'")
        if not server.current():
            raise TmuxError("server changed during install")
        if data.get("resurrect"):
            resurrect.apply(server, data["resurrect"])
        if session_side and ui:
            server.publish(f"set -s @am_side_config {side.width}:{side.min_work}:{side.start}:{side.position.value}",
                           "set -s @am_session_side 1")
        for key, action in keys.items():
            command = key_command(server, action, session_side, side.position)
            server.publish(shlex.join(["bind", "-T", "prefix", key, *command]))
        bound = bindings(server)
        data["keys"] = {key: bound[key] for key in keys}
        save(server, data)
        for scope, names in hooks.items():
            for name in names:
                server.publish(shlex.join(["set-hook", scope, name, schedule.dispatch(server)]))
        schedule.watch(server, backend)
        for name, value in formats.items():
            put_format(server, name, value)
        server.publish(*(f"set -s @am_{k} 0" for k in COUNTERS))
        schedule.arm(server, "periodic", schedule.interval(backend))
        server.publish(schedule.launch(server))


def monitor_issues(server: Server, sessions: list[str]) -> list[str]:
    expected = schedule.dispatch(server, True)
    issues = []
    for line in sessions:
        sid, _, command = line.partition(" ")
        if command and command != expected:
            issues.append(f"conflicting @am_watch on {sid}, resolve the conflict before reloading the monitor")
            continue
        try:
            registrations = server.call("show-hooks", "-B", "-t", sid).splitlines()
            hooks = server.call("show-hooks", "-t", sid).splitlines()
            if (command == expected and schedule.WATCH in registrations
                    and any(h.startswith("@am_watch ") for h in hooks)):
                continue
        except TmuxError:
            pass
        issues.append(f"missing or stale monitor on {sid}, reload the monitor")
    return issues


def doctor(server: Server) -> str:
    import subprocess
    data = manifest(server)
    version = subprocess.run(["tmux", "-V"], text=True, check=True, capture_output=True,
                             timeout=0.3).stdout.strip()
    backend, stamp = server.call("display", "-p", "#{@am_backend}:#{@am_last_scan}").split(":")
    age = int(time.time()) - int(stamp) if stamp.isdigit() else None
    installed = bindings(server)
    expected = data.get("keys", {})
    keys = sum(installed.get(key) == value for key, value in expected.items())
    expected_hooks = sum(map(len, data.get("hooks", {}).values()))
    hooks = len(owned_hooks(server, data.get("hooks", {}), server.epoch))
    lines = [f"client {version}, server {server.version}, backend {backend or 'disabled'}",
             f"{keys}/{len(expected)} keys, {hooks}/{expected_hooks} hooks",
             f"last scan {age}s ago" if age is not None else "no successful scan"]
    if keys != len(expected) or hooks != expected_hooks:
        lines.append("missing bindings or hooks, check for conflicts and reload the monitor")
    if backend == "monitor":
        sessions = server.call(*schedule.SESSIONS).splitlines()
        issues = monitor_issues(server, sessions)
        lines.append(f"{len(sessions) - len(issues)}/{len(sessions)} session monitors")
        lines.extend(issues)
    elif backend == "poll":
        lines.append("monitor hooks or generation unavailable, polling every 2s")
    ticket = server.call("show", "-sqv", "@am_periodic")
    if server.epoch and (schedule.expired(ticket) or age is None or age > schedule.stale_after(backend)):
        lines.append("check timer or run scan to repair")
    mode = resume.mode(server)
    lines.append("chat resume " + mode)
    if setting(server, "resurrect", "off") == "on":
        lines.extend(resurrect.diagnose(server, data.get("resurrect"), mode))
    elif mode == "auto":
        lines.append("automatic restore requires @agent-monitor-resurrect on")
    return "\n".join(lines + data.get("warnings", []))
