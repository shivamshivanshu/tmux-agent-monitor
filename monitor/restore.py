"""Bind a protected save to the upstream layout and authorize new panes after restore."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shlex
import socket
import stat
from contextlib import ExitStack
from pathlib import Path

from . import inventory, process, resurrect, resume, sidebar
from .tmux import Server, TmuxError

ADAPTER = Path(__file__).with_name("restore.sh")
# tmux-resurrect cff343c. The adapter relies on restore_pane's dynamic locals.
SCRIPTS = ("helpers.sh", "variables.sh", "restore.sh", "process_restore_helpers.sh", "save.sh")
CHECKSUM = "e8f395553bc108d07f9990f47f570f4ecdafef17b62d27d85dc9651d95345e7d"
SAFE = re.compile(r"/[a-zA-Z0-9_./+-]+")


def compatible(script: Path) -> bool:
    try:
        data = b"".join((script.parent / f).read_bytes() for f in SCRIPTS)
        return (resurrect.executable(script) and ADAPTER.is_file() and SAFE.fullmatch(resume.LAUNCH) is not None
                and hashlib.sha256(data).hexdigest() == CHECKSUM)
    except OSError:
        return False


def compatible_options(server: Server) -> bool:
    return (not server.call("show", "-gv", "default-command") and "," not in server.socket
            and not any(server.call("show", "-gqv", "@resurrect-hook-" + hook)
                        for hook in ("pre-restore-all", "pre-restore-pane-processes", "post-restore-all")))


def directory(server: Server) -> Path:
    home = Path.home()
    custom = server.call("show", "-gqv", "@resurrect-dir")
    if custom:
        return Path(custom.replace("$HOME", str(home)).replace("$HOSTNAME", socket.gethostname())
                    .replace("~", str(home)))
    legacy = home / ".tmux/resurrect"
    return legacy if legacy.is_dir() else Path(os.getenv("XDG_DATA_HOME") or home / ".local/share") / "tmux/resurrect"


def layout(folder: Path, expected: dict[str, str] | None = None) -> str:
    last = folder / "last"
    link = last.lstat()
    if not stat.S_ISLNK(link.st_mode) or not re.fullmatch(r"tmux_resurrect_[0-9]{8}T[0-9]{6}\.txt", os.readlink(last)):
        raise TmuxError("unrecognized layout")
    fd = os.open(last, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * resume.LIMIT:
            raise TmuxError("invalid layout")
        data = stream.read(info.st_size + 1)
    rows = {}
    for line in data.decode().splitlines():
        if not line.startswith("pane"):
            continue
        fields = line.split("\t")
        if (len(fields) != 11 or fields[0] != "pane" or not fields[2].isdigit()
                or not fields[5].isdigit() or not fields[7].startswith(":/")):
            raise TmuxError("malformed pane row")
        key = f"{fields[1]}:{fields[2]}.{fields[5]}"
        if key in rows:
            raise TmuxError("duplicate pane")
        rows[key] = fields[7][1:].replace("\\ ", " ")
    if not rows or (expected is not None and rows != expected):
        raise TmuxError("layout did not match live panes")
    identity = (last, link.st_dev, link.st_ino, link.st_ctime_ns, info.st_dev, info.st_ino, info.st_ctime_ns)
    return hashlib.sha256(str(identity).encode() + data).hexdigest()


def verified(server: Server, snap: resume.Snapshot, folder: Path) -> bool:
    return (server.current() and resume.mode(server) == "auto" and compatible_options(server)
            and directory(server) == folder and SAFE.fullmatch(str(folder)) is not None
            and resume.read(resume.path()).latest == snap and layout(folder) == snap.layout)


def eligible(server: Server, before: resume.Layout, snap: resume.Snapshot) -> dict[str, int]:
    free = set()
    refs = inventory.read(server)
    if len(refs) != len(before.panes):
        raise TmuxError("unverified existing panes")
    if len(refs) == 1:
        ref, = refs
        processes = process.snapshot(refs)
        shell = server.call("show", "-gv", "default-shell")
        root = processes.get(ref.root)
        if (root and root.name == Path(shell).name and root.foreground == root.group
                and not any(p.pid != root.pid and p.tty == root.tty for p in processes.values())
                and not server.call("display", "-pt", ref.pane, "#{pane_start_command}")):
            free.add(ref.pane)
    return {chat.target: i for i, chat in enumerate(snap.chats)
            if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", chat.session)
            and "#" not in chat.cwd and "\\" not in chat.cwd and os.path.isdir(chat.cwd)
            and (chat.target not in before.panes or before.panes[chat.target][0] in free)}


def seal(server: Server, snap: resume.Snapshot, folder: Path, before: resume.Layout,
         choices: dict[str, int], token: str) -> None:
    after = resume.layout(server, inventory.read(server))
    prior = {pane for pane, _ in before.panes.values()}
    commands = []
    for target, index in choices.items():
        chat = snap.chats[index]
        pane, cwd = after.panes.get(target, ("", ""))
        if not pane or pane in prior or cwd != chat.cwd:
            continue
        pid, cmd = server.call("display", "-pt", pane, "#{pane_pid} #{pane_start_command}").split(" ", 1)
        launch = [resume.LAUNCH, snap.generation, str(index), token]
        prefix = f"cat '{folder}/restore/pane_contents//pane-{target}'; exec "
        argv = shlex.split(cmd)
        scrollback = prefix + " ".join(launch)
        if (argv != launch and argv != [scrollback] and cmd != scrollback) or not pid.isdigit():
            continue
        marker = f"{server.epoch}:{pane}:{pid}:{token}"
        commands.append(f"set -pt {pane} @am_launch {marker}")
    if commands:
        commands.insert(0, f"set -s @am_resumed {snap.generation}")
    if server.call("show", "-sqv", "@am_session_side") == "1":
        retained = {target.partition(":")[0] for target, (pane, _) in after.panes.items() if pane in prior}
        for name, enabled in snap.panels.items():
            if name not in after.panels or name in retained:
                continue
            sid, _ = after.panels[name]
            option = sidebar.option(sid)
            commands.append(f"set -s {option} on" if enabled else f"set -su {option}")
            commands.append(f"set -t '{sid}' @am_side_seen 1")
    if verified(server, snap, folder) and server.call("show", "-sqv", "@am_restoring") == token:
        server.publish(*commands)


def restore(server: Server, manual: bool, timeout: float = 90) -> int:
    with ExitStack() as gate:
        with server.writer():
            fd = gate.enter_context(server.save_lock())
            script = resurrect.original(server, not manual, restoring=True)
        snap = None
        try:
            folder = directory(server)
            latest = resume.read(resume.path()).latest if resume.mode(server) == "auto" else None
            if latest and latest.layout and compatible(script) and verified(server, latest, folder):
                with server.writer():
                    active = resurrect.panels(server)
                    focus = resurrect.remember(server, active)
                    gate.callback(resurrect.recover, server, fd, focus)
                    sidebar.cleanup(server, reload=True, panels=active)
                    if resurrect.launches(server):
                        raise TmuxError("panel removal incomplete")
                before = resume.layout(server, inventory.read(server))
                consumed = server.call("show", "-sqv", "@am_resumed") == latest.generation
                choices = {} if consumed else eligible(server, before, latest)
                token = secrets.token_hex(16)
                rows = [f"{target}\t{i}\t{latest.chats[i].cwd}" for target, i in choices.items()]
                # Identical upstream saves can replace the chat without changing last.
                # Check before entry because scrollback extraction may create restore/.
                if verified(server, latest, folder) and folder.stat().st_mtime_ns == latest.directory_mtime_ns:
                    server.publish(f"set -s @am_restoring {token}")
                    gate.callback(server.publish, "set -su @am_restoring")
                    snap = latest
        except resume.ERRORS:
            pass
        if not snap:
            return resurrect.run(script, [], fd, timeout)
        args = ["-c", '. "$1"', str(script), str(ADAPTER), str(resurrect.RESTORE),
                server.socket, resume.LAUNCH, snap.generation, token, snap.layout, *rows]
        status = resurrect.run(Path("bash"), args, fd, timeout)
        if not status:
            try:
                with server.writer():
                    if script == resurrect.original(server, not manual, restoring=True):
                        seal(server, snap, folder, before, choices, token)
            except resume.ERRORS:
                pass
        return status


def main(args: list[str]) -> int:
    try:
        if args == ["--check"]:
            return int(layout(Path(os.environ["AM_FOLDER"])) != os.environ["AM_LAYOUT"])
        if args not in ([], ["--manual"]):
            return 2
        return restore(Server.connect(), bool(args))
    except (*resume.ERRORS, TypeError, KeyError):
        return 1
