import base64
import os
import re
import secrets
import shlex
import time
from dataclasses import astuple, dataclass
from enum import StrEnum

from . import inventory, navigate, schedule
from .inventory import Client
from .tmux import Server, TmuxError

EVENTS = ("client-resized", "window-resized", "window-layout-changed", "window-zoomed",
          "window-unzoomed", "window-linked", "window-unlinked", "pane-exited")
GEOMETRY = "#{P:#{pane_id}_#{pane_left}_#{pane_top}_#{pane_width}_#{pane_height}-}"
IDS = "#{P:#{pane_id}-}"
LAST = "#{P:#{?pane_last,#{pane_id},}}"
WINDOW = ("#{session_id}:#{window_id}:#{window_active}:#{window_linked}:#{session_attached}:"
          "#{window_width}:#{window_zoomed_flag}:#{P:#{synchronize-panes}}:"
          "#{P:#{?pane_active,#{pane_id},}}:" + LAST + ":" + GEOMETRY)


class Position(StrEnum):
    LEFT = "left"
    RIGHT = "right"


@dataclass(frozen=True)
class Settings:
    width: int = 34
    min_work: int = 80
    start: str = "on"
    position: Position = Position.RIGHT

    def token(self) -> str:
        return f"{self.width}:{self.min_work}:{self.start}:{self.position}"

    @classmethod
    def parse(cls, value: str) -> Settings:
        width, minimum, start, position = value.split(":")
        return cls(int(width), int(minimum), start, Position(position))


def option(session: str) -> str:
    return "@am_side_" + session[1:]


def guarded(target: str, condition: str, commands: list[str]) -> str:
    return shlex.join(["if-shell", "-F", "-t", target, condition, " ; ".join(commands)])


@dataclass(frozen=True)
class Window:
    session: str
    window: str
    active: str
    linked: str
    attached: str
    width: str
    zoom: str
    sync: str
    selected: str
    last: str
    geometry: str
    layout: str

    @property
    def isolated(self) -> bool:
        return self.linked == "0" and "1" not in self.sync

    def eligible(self, session: str, settings: Settings) -> bool:
        return (self.session == session and self.isolated and self.active == "1"
                and self.attached != "0" and int(self.width) >= settings.width + 1 + settings.min_work)

    def check(self) -> str:
        return "#{==:" + WINDOW + "," + ":".join(astuple(self)[:-1]) + "}"


@dataclass(frozen=True)
class Launch:
    session: str
    epoch: str
    nonce: str
    pane: str = ""
    pid: str = ""
    width: str = ""
    geometry: str = ""
    layout: str = ""

    @classmethod
    def parse(cls, session: str, value: str) -> Launch | None:
        match = re.fullmatch(r"([a-f0-9]{24}):([a-f0-9]{24})(?::(%\d+):(\d+)"
                             r"(?::(\d+))?(?::([%_0-9-]+):([\w=-]+))?)?", value)
        return cls(session, *match.groups("")) if match else None

    @property
    def marker(self) -> str:
        suffix = f" --epoch {self.epoch} panel {self.session[1:]} {self.nonce}"
        return "#{m:*" + suffix + ",#{pane_start_command}}"

    @property
    def identity(self) -> str:
        return f"{self.epoch}:{self.nonce}:{self.pane}:{self.pid}"

    def check(self, source: Window) -> str:
        root = "#{==:#{pane_id}:#{pane_pid}," + self.pane + ":" + self.pid + "}"
        owner = "#{&&:" + self.marker + "," + root + "}"
        return "#{&&:" + owner + "," + source.check() + "}"


def window(server: Server, target: str, side: Launch | None = None) -> Window | None:
    marker = side.marker if side else "1"
    fmt = marker + ":#{pane_id}:#{pane_pid}:" + WINDOW + ":#{window_layout}"
    result = server.call("display", "-pt", target, fmt)
    valid, pane, pid, *fields = result.split(":", 14)
    if side and (valid != "1" or pane != side.pane or pid != side.pid):
        return None
    return Window(*fields) if fields[1] else None


def work_pane(server: Server, client: Client, value: str) -> str:
    side = Launch.parse(client.session, value)
    if side and side.epoch == server.epoch and side.pane == client.pane:
        source = window(server, client.pane, side)
        if source and source.session == client.session and source.window == client.window:
            return source.last
    return client.pane


def panel_command(server: Server, session: str, nonce: str) -> list[str]:
    return [schedule.CLI, "--server", str(server.pid), "--epoch", server.epoch, "panel", session[1:], nonce]


def placement(server: Server, dest: Window, session: str, side: Launch | None, settings: Settings) -> str:
    name = option(session)
    flags = "-bhdf" if settings.position == Position.LEFT else "-hdf"
    split = [flags, "-l", str(settings.width), "-t", dest.window]
    if side:
        commands = [shlex.join(["move-pane", *split, "-s", side.pane])]
        target = side.pane
        owner = side.identity
    else:
        corner = dest.window + ".{top-" + settings.position + "}"
        target = shlex.quote(corner)
        nonce = secrets.token_hex(12)
        pending = f"{server.epoch}:{nonce}"
        owner = pending + ":#{pane_id}:#{pane_pid}"
        commands = [
            f"set -s {name} {pending}",
            shlex.join(["split-window", *split, *panel_command(server, session, nonce)]),
            f"set -pt {target} synchronize-panes off",
            f"set -pt {target} remain-on-exit off",
            f"set -sF -t {target} {name} '{owner}'",
        ]
    layout = base64.urlsafe_b64encode(dest.layout.encode()).decode()
    commands.append(f"set -sF -t {target} {name} '{owner}:{dest.width}:{GEOMETRY}:{layout}'")
    return guarded(dest.window, dest.check(), commands)


def resize(server: Server, source: Window, side: Launch, settings: Settings) -> None:
    edge = "#{==:#{pane_at_top}#{pane_at_bottom}#{pane_at_" + settings.position + "},111}"
    commands = [
        guarded(side.pane, edge, [f"resize-pane -t {side.pane} -x {settings.width}"]),
        f"set -s {option(side.session)} {side.identity}:{source.width}",
    ]
    server.publish(guarded(side.pane, side.check(source), commands))


def original_layout(side: Launch) -> str:
    try:
        return base64.urlsafe_b64decode(side.layout).decode()
    except ValueError:
        return ""


def restore(source: Window, side: Launch) -> list[str]:
    layout = original_layout(side)
    if not layout or not side.geometry:
        return []
    ids = [p for p in re.findall(r"%\d+", side.geometry) if p != side.pane]
    if not ids or "\0" in layout:
        return []
    focus = source.last if source.selected == side.pane else source.selected
    commands = [shlex.join(["select-layout", "-t", source.window, layout])]
    if focus in ids:
        commands.append("select-pane -t " + focus)
    survivors = "#{==:" + IDS + "," + "".join(p + "-" for p in ids) + "}"
    return [guarded(source.window, survivors, commands)]


def remove(server: Server, session: str, source: Window, side: Launch,
           keep: bool, dest: Window | None = None, settings: Settings = Settings()) -> None:
    name = option(session)
    if dest:
        mutation = [placement(server, dest, session, side, settings)]
    else:
        mutation = ["kill-pane -t " + side.pane,
                    f"set -s {name} on" if keep else f"set -su {name}"]
    commands = []
    zoom = source.zoom == "1" and source.selected != side.pane
    if zoom:
        commands.append("resize-pane -Zt " + source.selected)
    after = restore(source, side)
    if after and zoom:
        commands.append(shlex.join(["if-shell", "-Ft", side.pane, "#{==:" + GEOMETRY + "," + side.geometry + "}",
                                    " ; ".join(mutation + after), " ; ".join(mutation)]))
    else:
        commands.extend(mutation)
        if source.geometry == side.geometry:
            commands.extend(after)
    if zoom and source.geometry.count("%") > 2:
        commands.append("resize-pane -Zt " + source.selected)
    server.publish(guarded(side.pane, side.check(source), commands))


def reconcile(server: Server, session: str, value: str, viewers: set[str],
              settings: Settings = Settings(), *, close: bool = False, keep: bool = True) -> None:
    name = option(session)
    side = source = None
    if value != "on":
        side = Launch.parse(session, value)
        if not side:
            server.publish("set -su " + name)
            return
        if not side.pane:
            # A split may have succeeded before registration failed. Resolve the
            # unique launch before allowing another split, even after a lost reply.
            found = server.call("list-panes", "-a", "-f", side.marker, "-F", "#{pane_id}:#{pane_pid}")
            if not found:
                server.publish(f"set -s {name} on" if keep else f"set -su {name}")
                return
            matches = set(found.splitlines())
            if len(matches) != 1:
                return
            pair = matches.pop()
            if not re.fullmatch(r"%\d+:\d+", pair):
                return
            side = Launch(session, side.epoch, side.nonce, *pair.split(":"))
            close = True
        source = window(server, side.pane, side)
        if not source or (server.epoch and side.epoch != server.epoch):
            server.publish("set -su " + name)
            return
        panes = source.geometry.count("%")
        if panes > 1 and not close and session in viewers and source.eligible(session, settings):
            if source.zoom == "0":
                if side.width and side.width != source.width:
                    resize(server, source, side, settings)
                return
            # tmux cannot rezoom the only surviving pane after removal.
            if panes == 2 and source.selected != side.pane:
                return
        if panes == 1 or source.zoom == "1":
            remove(server, session, source, side, keep)
            if not close and (panes == 1 or source.active == "0") and server.call("show", "-sqv", name) == "on":
                reconcile(server, session, "on", viewers, settings)
            return

    dest = window(server, session + ":") if not close else None
    if dest and (session not in viewers or not dest.eligible(session, settings) or dest.zoom == "1"):
        if not source:
            return
        dest = None
    if source and side:
        if not dest or source.session != session or not source.isolated:
            remove(server, session, source, side, keep)
        elif dest.window != source.window:
            remove(server, session, source, side, keep, dest, settings)
    elif dest:
        server.publish(placement(server, dest, session, None, settings))
    elif not keep or (not close and not dest):
        server.publish("set -su " + name)


def entries(server: Server) -> list[tuple[str, str]]:
    return parse_entries(server.call("show", "-s"))


def parse_entries(options: str) -> list[tuple[str, str]]:
    return [("$" + sid, value) for sid, value in re.findall(
        r'^@am_side_(\d+) "?([^"\n]+)"?$', options, re.M)]


def sync(server: Server, *, hidden_only: bool = False) -> set[str] | None:
    try:
        # A save can begin only under this caller's writer lock.
        with server.save_lock():
            pass
    except BlockingIOError:
        return set(server.call("show", "-sqv", "@am_save_views").split())
    try:
        options = server.call("show", "-s")
        if re.search(r"^@am_save_views ", options, re.M):
            server.publish("set -su @am_save_views")
        config = re.search(r'^@am_side_config "?([^"\n]+)"?$', options, re.M)
        if not config:
            return None
        settings = Settings.parse(config[1])
        active = dict(parse_entries(options))
        live = set()
        if settings.start == "on":
            sessions = server.call("list-sessions", "-F", "#{session_id}:#{?#{@am_side_seen},1,0}")
            for line in sessions.splitlines():
                session, seen = line.split(":")
                live.add(session)
                if seen == "1":
                    continue
                if session not in active:
                    server.publish(f"set -s {option(session)} on")
                    active[session] = "on"
                server.publish(f"set -t '{session}' @am_side_seen 1")
        if not active:
            return None
        viewers = {c.session for c in inventory.clients(server)}
    except TmuxError, ValueError:
        return None
    for session, value in active.items():
        if hidden_only and value != "on":
            continue
        if value == "on" and session in live and session not in viewers:
            continue
        try:
            reconcile(server, session, value, viewers, settings)
        except TmuxError:
            continue
    return None


def close(server: Server, session: str, value: str, keep: bool = False) -> None:
    # A skipped guard reports success. A failed layout restore reports failure
    # even when the pane and ownership record are already gone.
    for _ in range(2):
        try:
            reconcile(server, session, value, set(), close=True, keep=keep)
        except TmuxError:
            pass
        value = server.call("show", "-sqv", option(session))
        if not value or (keep and value == "on"):
            return
    raise TmuxError("sidebar changed during cleanup")


def cleanup(server: Server, reload: bool, *, panels: list[tuple[Launch, Window]] | None = None) -> None:
    if panels is not None:
        for side, source in panels:
            remove(server, side.session, source, side, keep=reload)
        return
    for session, value in entries(server):
        close(server, session, value, keep=reload)
    if not reload:
        seen = server.call("list-sessions", "-f", "#{@am_side_seen}", "-F", "#{session_id}")
        for session in seen.splitlines():
            server.publish(f"set -ut '{session}' @am_side_seen")


def toggle(server: Server, client: Client) -> None:
    with server.writer():
        navigate.verify_client(server, client)
        if server.call("show", "-sqv", "@am_session_side") != "1":
            return
        server.publish(f"set -t '{client.session}' @am_side_seen 1")
        name = option(client.session)
        value = server.call("show", "-sqv", name)
        if value:
            close(server, client.session, value)
        else:
            server.publish(f"set -s {name} on")
            sync(server)


def run(server: Server, session: str, nonce: str) -> None:
    import curses

    from .picker import Mouse, Picker, setup_screen

    pane = os.environ.get("TMUX_PANE", "")
    if not re.fullmatch(r"%\d+", pane):
        return
    identity = Launch(session, server.epoch, nonce, pane, str(os.getpid())).identity
    name = option(session)

    def claimed(value: str) -> bool:
        return value == identity or value.startswith(identity + ":")

    with server.writer():
        if not claimed(server.call("show", "-sqv", name)):
            return

    def loop(screen: curses.window) -> None:
        with setup_screen():
            watch(screen)

    def watch(screen: curses.window) -> None:
        picker = None
        fmt = server.guard + " #{window_id} #{" + name + "}"
        while True:
            try:
                result = server.call("display", "-pt", pane, fmt, ";", *inventory.CLIENTS)
                live, _, viewers = result.partition("\n")
                current, wid, value = live.split(" ", 2)
                if current != "1" or not claimed(value):
                    return
                viewer = next((c for c in inventory.parse_clients(viewers)
                               if c.session == session and c.window == wid), None)
                if not viewer:
                    time.sleep(0.2)
                    continue
                if not picker:
                    picker = Picker(server, viewer, "session")
                picker.client = viewer
                key = picker.read_key(screen)
                if key is None or key == curses.KEY_RESIZE:
                    continue
                # tmux sends wheel events to the hovered pane without selecting it.
                clients = inventory.clients(server)
                if isinstance(key, Mouse) and key.scroll:
                    active = [c for c in clients if c.window == wid]
                else:
                    active = [c for c in clients if c.pane == pane]
                if len(active) != 1 or active[0].session != session:
                    continue
                picker.client = active[0]
                if picker.key(key):
                    with server.writer():
                        navigate.verify_client(server, active[0])
                        close(server, session, value)
                    return
            except curses.error:
                continue
            except TmuxError:
                time.sleep(0.2)

    curses.wrapper(loop)
