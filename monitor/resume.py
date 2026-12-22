"""Private latest snapshot and per-owner hook associations."""

import fcntl
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import codec, inventory, navigate, process, schedule, sidebar
from .agents import AGENTS
from .codec import UUID
from .installation import setting
from .model import Event, Identity, Kind, PaneRef
from .tmux import Server, TmuxError

LIMIT = 1 << 20
MAX_LIVE = 512
ERRORS = (OSError, TmuxError, ValueError)


def mode(server: Server) -> str:
    value = server.call("show", "-gqv", "@agent-monitor-resume")
    return value if value in ("manual", "auto") else "off"


@dataclass(frozen=True)
class Chat:
    kind: Kind
    uuid: str
    cwd: str
    session: str
    window: int
    pane: int

    @property
    def target(self) -> str:
        return f"{self.session}:{self.window}.{self.pane}"


@dataclass(frozen=True)
class Snapshot:
    generation: str
    chats: tuple[Chat, ...]
    panels: dict[str, bool]
    layout: str = ""
    directory_mtime_ns: int = 0


@dataclass(frozen=True)
class Live:
    revision: int
    uuid: str


@dataclass(frozen=True)
class State:
    version: int
    cleared: int
    ticket: str
    live: dict[str, Live]
    latest: Snapshot | None


def generation(nonce: str, chats: tuple[Chat, ...]) -> str:
    return nonce + codec.digest_id(nonce + json.dumps([asdict(chat) for chat in chats]))


def valid_text(value: str) -> bool:
    return bool(value and value.isprintable() and "\ufffd" not in value)


def valid_name(name: str) -> bool:
    return valid_text(name) and ":" not in name and "." not in name


def valid(state: State) -> bool:
    if (type(state.version) is not int or state.version != 1 or type(state.cleared) is not int
            or not 0 <= state.cleared < 2**63 or not re.fullmatch("[0-9a-f]{32}", state.ticket)
            or len(state.live) > MAX_LIVE):
        return False
    for key, live in state.live.items():
        if (not re.fullmatch(r"(?:[0-9a-f]{32}:){2}%[0-9]+:[0-9a-f]{32}", key)
                or type(live.revision) is not int or not 0 < live.revision < 2**63
                or not UUID.fullmatch(live.uuid)):
            return False
    snap = state.latest
    if snap is None:
        return True
    if (not re.fullmatch("[0-9a-f]{64}", snap.generation)
            or snap.generation != generation(snap.generation[:32], snap.chats)
            or not re.fullmatch("(?:[0-9a-f]{64})?", snap.layout)
            or type(snap.directory_mtime_ns) is not int or snap.directory_mtime_ns < 0
            or not isinstance(snap.panels, dict)
            or not all(valid_name(k) and type(v) is bool for k, v in snap.panels.items())
            or len({c.target for c in snap.chats}) != len(snap.chats)):
        return False
    return all(UUID.fullmatch(c.uuid) and valid_name(c.session) and valid_text(c.cwd)
               and c.cwd.startswith("/") and all(type(i) is int and 0 <= i < 2**32
                                                 for i in (c.window, c.pane)) for c in snap.chats)


def path() -> Path:
    base = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state")
    if not base.is_absolute():
        raise TmuxError("invalid state directory")
    directory = base / "tmux-agent-monitor"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
        raise TmuxError("unsafe resume directory")
    return directory / "resume.json"


def read(file: Path, *, discard: bool = False) -> State:
    empty = State(1, 0, secrets.token_hex(16), {}, None)
    try:
        fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return empty
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode != stat.S_IFREG | 0o600 or info.st_nlink != 1:
            raise TmuxError("unsafe resume state")
        if discard:
            return empty
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(LIMIT + 1)
    finally:
        os.close(fd)
    if len(data) > LIMIT:
        raise TmuxError("oversized resume state")
    try:
        raw = json.loads(data.decode())
        raw["live"] = {key: Live(**value) for key, value in raw["live"].items()}
        snap = raw["latest"]
        if snap is not None:
            for chat in snap["chats"]:
                chat["kind"] = Kind(chat["kind"])
            snap["chats"] = tuple(Chat(**chat) for chat in snap["chats"])
            raw["latest"] = Snapshot(**snap)
        state = State(**raw)
        if valid(state):
            return state
    except TypeError, AttributeError, KeyError, ValueError, RecursionError:
        pass
    raise TmuxError("invalid resume state")


@contextmanager
def locked(*, hook: bool = False, discard: bool = False) -> Iterator[tuple[Path, State]]:
    file = path()
    fd = os.open(file.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if hook else 0))
        yield file, read(file, discard=discard)
    finally:
        os.close(fd)


def write(file: Path, state: State) -> None:
    data = codec.compact_json(asdict(state))
    if len(data) > LIMIT or not valid(state):
        raise TmuxError("cannot save resume state")
    fd, temporary = tempfile.mkstemp(dir=file.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(temporary, file)
    finally:
        Path(temporary).unlink(missing_ok=True)


def clear() -> None:
    with locked(discard=True) as (file, state):
        write(file, replace(state, cleared=time.time_ns()))


def prefix(server: Server) -> str:
    return codec.digest_id(server.socket) + ":" + codec.digest_id(f"{server.pid}:{server.epoch}") + ":"


def previous_revision(server: Server, pane: str, revision: int) -> int | None:
    if mode(server) == "off":
        return None
    previous = int(server.call("show", "-pqv", "-t", pane, "@am_chat_revision") or "0")
    return previous if previous < revision else None


def remember(server: Server, ref: PaneRef, owner: Identity, revision: int, previous: int,
             received: int, event: str, session: str) -> None:
    with locked(hook=True) as (file, state):
        if received <= state.cleared:
            return
        base = prefix(server) + ref.pane + ":"
        key = base + owner.fingerprint
        old = state.live.get(key)
        live = {k: v for k, v in state.live.items() if not k.startswith(base)}
        if event == Event.END:
            if old and old.revision == previous and UUID.fullmatch(session) and session.lower() != old.uuid.lower():
                session = old.uuid
            else:
                session = ""
        if UUID.fullmatch(session):
            live[key] = Live(revision, session)
        write(file, replace(state, live=dict(list(live.items())[-MAX_LIVE:])))


def conflicts(ref: PaneRef, owner: Identity, live: Live) -> bool:
    hint = codec.decode_hint(ref.inbox)
    state = codec.decode(ref.record)
    for item in (hint, state):
        if (item and item.kind == owner.kind and item.fingerprint == owner.fingerprint
                and item.revision > live.revision
                and ((item.session and item.session != codec.session_digest(live.uuid))
                     or (item == hint and hint.event == Event.END))):
            return True
    return False


@dataclass(frozen=True)
class Layout:
    panels: dict[str, tuple[str, bool]]
    panes: dict[str, tuple[str, str]]


@dataclass(frozen=True)
class Capture:
    layout: Layout
    chats: dict[str, tuple[Chat, int]]


def layout(server: Server, refs: list[PaneRef],
           visit_chat: Callable[[PaneRef, str, str, str], None] | None = None) -> Layout:
    active = dict(sidebar.entries(server))
    panels, panes = {}, {}
    fmt = ("#{pane_id}:#{pane_pid}:#{session_id}:#{window_id}:#{window_index}:#{pane_index}"
           "\t#{session_name}\t#{pane_current_path}")
    if visit_chat:
        fmt += "\t#{@am_chat_revision}"
    for ref in refs:
        if ref.dead or len(ref.aliases) != 1:
            continue
        alias, = ref.aliases
        expected = f"{ref.pane}:{ref.root}:{alias.session}:{alias.window}:{alias.index}:{ref.index}"
        fields = server.call("display", "-pt", ref.pane, fmt).split("\t")
        if len(fields) != (4 if visit_chat else 3) or fields[0] != expected:
            continue
        _, name, cwd = fields[:3]
        if not valid_name(name) or not valid_text(cwd) or not cwd.startswith("/"):
            continue
        target = f"{name}:{alias.index}.{ref.index}"
        if target in panes:
            raise TmuxError("ambiguous pane")
        panes[target] = ref.pane, cwd
        panels[name] = alias.session, alias.session in active
        if visit_chat:
            visit_chat(ref, name, cwd, fields[3])
    return Layout(panels, panes)


def collect(server: Server) -> Capture:
    refs = inventory.read(server)
    owners = process.candidates_by_root(refs)
    server_prefix = prefix(server)
    live = read(path()).live
    chats = {}

    def visit_chat(ref: PaneRef, name: str, cwd: str, revision: str) -> None:
        candidates = owners[ref.root]
        owner = process.identify(ref, candidates)
        if (not isinstance(owner, Identity) or owner.stopped
                or owner.group != candidates[ref.root].foreground):
            return
        key = server_prefix + ref.pane + ":" + owner.fingerprint
        entry = live.get(key)
        if (entry and str(entry.revision) == revision and not conflicts(ref, owner, entry)
                and os.path.isdir(cwd)):
            chats[key] = Chat(owner.kind, entry.uuid, cwd, name, ref.aliases[0].index, ref.index), entry.revision

    observed = layout(server, refs, visit_chat)
    return Capture(observed, chats)


def begin(*, protected: bool) -> str:
    ticket = secrets.token_hex(16)
    with locked() as (file, state):
        latest = state.latest
        if latest and protected:
            latest = replace(latest, layout="")
        write(file, replace(state, ticket=ticket, latest=latest))
    return ticket


def publish(server: Server, ticket: str, before: Capture, layout: str = "",
            directory_mtime_ns: int = 0) -> int:
    with server.writer(inbox=True):
        after = collect(server)
        if not server.current() or mode(server) == "off":
            raise TmuxError("resume disabled")
        if before.layout != after.layout:
            raise TmuxError("layout changed during save")
        chats = tuple(chat for key, (chat, rev) in after.chats.items() if before.chats.get(key) == (chat, rev))
        panels = {name: enabled for name, (_, enabled) in after.layout.panels.items()}
        snap = Snapshot(generation(ticket, chats), chats, panels, layout, directory_mtime_ns)
        with locked() as (file, state):
            if state.ticket != ticket:
                raise TmuxError("save superseded")
            scope = codec.digest_id(server.socket) + ":"
            live = {k: v for k, v in state.live.items() if not k.startswith(scope) or k in after.chats}
            write(file, replace(state, live=live, latest=snap))
        return len(chats)


def save(server: Server) -> int:
    if mode(server) == "off":
        raise TmuxError("resume disabled")
    return publish(server, begin(protected=False), collect(server))


LAUNCH = str(Path(schedule.CLI).with_name("agent-monitor-launch"))


def open_chat(server: Server, client: inventory.Client, snap: Snapshot, index: int) -> None:
    if mode(server) == "off" or read(path()).latest != snap:
        raise TmuxError("saved chats changed")
    navigate.verify_client(server, client)
    server.call("new-window", "-t", client.session + ":", LAUNCH, snap.generation, str(index))


def authorized(server: Server, pane: str, token: str) -> bool:
    deadline = time.monotonic() + 95
    expected = f"{server.epoch}:{pane}:{os.getpid()}:{token}"
    while time.monotonic() < deadline:
        marker = server.call("display", "-pt", pane, "#{@am_launch} #{@am_restoring}")
        if marker.partition(" ")[0] == expected:
            server.call("set", "-pu", "-t", pane, "@am_launch")
            return True
        if marker != " " + token:
            return False
        time.sleep(0.1)
    return False


def launcher(kind: Kind, configured: str) -> list[str]:
    command = shlex.split(configured) or [kind.value]
    if not shutil.which(command[0]):
        raise TmuxError(f"{command[0]} is not an executable on PATH")
    return command


def launch(args: list[str]) -> None:
    server = Server.connect()
    pane = os.environ.get("TMUX_PANE", "")
    if not server.epoch or not re.fullmatch(r"%[0-9]+", pane) or len(args) not in (2, 3):
        return
    generation, index, *automatic = args
    if automatic and not authorized(server, pane, automatic[0]):
        return
    snap = read(path()).latest
    if not snap or snap.generation != generation or not index.isdigit() or int(index) >= len(snap.chats):
        return
    chat = snap.chats[int(index)]
    current = mode(server)
    if current == "off" or not server.current() or (automatic and (
            current != "auto" or not snap.layout or server.call("show", "-gqv", "@agent-monitor-resurrect") != "on")):
        return
    if server.call("display", "-pt", pane, "#{pane_id}:#{pane_pid}") != f"{pane}:{os.getpid()}":
        return
    command = launcher(chat.kind, setting(server, f"resume-{chat.kind}", ""))
    os.chdir(chat.cwd)
    subprocess.run([*command, *AGENTS[chat.kind].resume_args(chat.uuid)], check=False)


def main(args: list[str]) -> None:
    try:
        launch(args)
    except KeyboardInterrupt:
        pass
    except ERRORS as error:
        print(f"agent-monitor: cannot resume chat: {error}", file=sys.stderr)
