import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .agents import AGENTS
from .agents.base import SKIP
from .codec import digest_id
from .model import Absent, Identity, Kind, PaneRef, Unknown

NAMES = {kind.value: kind for kind in Kind}
INTERPRETER = re.compile(r"(?:python(?:3(?:\.\d+)?)?|node|bash|sh|zsh)")
VERSION = re.compile(r"\d+\.\d+\.\d+")
VERSIONED_DIRS = {".local/share/claude/versions": Kind.CLAUDE}
PROC_PIDPATHINFO_MAXSIZE = 4096


@dataclass(frozen=True, slots=True)
class Process:
    pid: int
    parent: int
    group: int
    tty: str
    foreground: int
    state: str
    start: str
    name: str
    kind: Kind | None = None
    evidence: str = ""
    headless: bool = False


def parse_stat(line: str) -> Process:
    name, tail = line.rsplit(")", 1)
    pid, comm = name.split(" (", 1)
    fields = tail.split()
    return Process(int(pid), int(fields[1]), int(fields[2]), fields[4], int(fields[5]),
                   fields[0], fields[19], comm)


def macos_executable(pid: int) -> Path | None:
    try:
        import ctypes

        pidpath = ctypes.cdll["/usr/lib/libproc.dylib"].proc_pidpath
        pidpath.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
        pidpath.restype = ctypes.c_int
        buffer = ctypes.create_string_buffer(PROC_PIDPATHINFO_MAXSIZE)
        if pidpath(pid, buffer, len(buffer)) > 0:
            return Path(os.fsdecode(buffer.value))
    except ImportError, AttributeError, OSError:
        return None
    return None


def native_kind(pid: int, name: str) -> Kind | None:
    if sys.platform == "darwin" and VERSION.fullmatch(name):
        executable = macos_executable(pid)
        for directory, kind in VERSIONED_DIRS.items():
            if executable == Path.home() / directory / name:
                return kind
    return NAMES.get(name)


def recognize(proc: Process, args: list[str]) -> Process:
    if not args:
        return proc
    name = os.path.basename(proc.name)
    evidence = "native"
    if INTERPRETER.fullmatch(name) or (sys.platform == "darwin" and name == "Python"):
        if len(args) < 2 or args[1].startswith("-"):
            return proc
        name = os.path.basename(args[1]).removesuffix(".js")
        args = args[1:]
        evidence = "script"
        kind = NAMES.get(name)
    else:
        kind = native_kind(proc.pid, name)
    if not kind:
        return proc
    flags = args[1:]
    if (flags and flags[0] in SKIP) or any(a in {"--version", "-V", "-h", "--help"} for a in flags):
        return replace(proc, headless=True)
    if AGENTS[kind].is_headless(flags):
        return replace(proc, headless=True)
    return replace(proc, kind=kind, evidence=evidence)


def linux_process(base: Path) -> Process:
    if base.stat().st_uid != os.getuid():
        raise PermissionError("different user")
    proc = parse_stat((base / "stat").read_text(errors="replace"))
    if proc.state not in "ZX" and (proc.name in NAMES or INTERPRETER.fullmatch(proc.name)
                                  or proc.name[:1].isdigit()):
        with (base / "cmdline").open("rb") as command:
            raw = command.read(32769)
        if len(raw) > 32768:
            raise PermissionError("incomplete arguments")
        proc = recognize(proc, os.fsdecode(raw).rstrip("\0").split("\0"))
    return proc


def linux_tree(root: int) -> dict[int, Process]:
    result = {}
    queue = [root]
    while queue:
        pid = queue.pop()
        if pid in result:
            continue
        base = Path("/proc") / str(pid)
        try:
            proc = linux_process(base)
            result[pid] = proc
            if not proc.kind or proc.group != proc.foreground:
                for thread in (base / "task").iterdir():
                    try:
                        queue.extend(map(int, (thread / "children").read_text().split()))
                    except FileNotFoundError:
                        continue
        except FileNotFoundError, ProcessLookupError:
            continue
    return result


def bsd_snapshot(timeout: float = 0.3, *, tty: str | None = None) -> dict[int, Process]:
    uid = str(os.getuid())
    # Darwin combines -U and -t by union. Filter the terminal selection by real UID below.
    selection = ["-t", tty] if tty else ["-U", uid]
    fmt = "ruid=,pid=,ppid=,pgid=,tpgid=,tty=,state=,lstart=,ucomm=,args="
    output = subprocess.run(["ps", "-ww", *selection, "-o", fmt],
                            check=True, capture_output=True, env=dict(os.environ, LC_ALL="C"),
                            timeout=timeout).stdout.decode("utf-8", "replace")
    result = {}
    for line in output.splitlines():
        fields = line.split(None, 13)
        if len(fields) != 14 or fields[0] != uid:
            continue
        fields = fields[1:]
        pid, parent, group, foreground, tty, state = fields[:6]
        proc = Process(int(pid), int(parent), int(group), tty, int(foreground),
                       state[0], " ".join(fields[6:11]), fields[11])
        result[proc.pid] = recognize(proc, fields[12].split())
    return result


def macos_snapshot(refs: list[PaneRef]) -> dict[int, Process]:
    terminals = [ref.tty for ref in refs if not ref.dead and ref.tty]
    if not terminals:
        return {}
    try:
        return bsd_snapshot(tty=",".join(terminals))
    except subprocess.CalledProcessError:
        # Darwin rejects the entire -t list if one terminal disappeared.
        return bsd_snapshot() if len(terminals) > 1 else {}


def snapshot(refs: list[PaneRef]) -> dict[int, Process]:
    if sys.platform == "darwin":
        try:
            return macos_snapshot(refs)
        except OSError, subprocess.SubprocessError, ValueError:
            return {}
    result = {}
    for ref in refs:
        if ref.dead:
            continue
        try:
            result.update(linux_tree(ref.root))
        except OSError, ValueError, IndexError:
            continue
    return result


def candidates_by_root(refs: list[PaneRef]) -> dict[int, dict[int, Process]]:
    processes = snapshot(refs)
    by_tty: dict[str, dict[int, Process]] = {}
    for proc in processes.values():
        by_tty.setdefault(proc.tty, {})[proc.pid] = proc
    return {ref.root: by_tty[processes[ref.root].tty] if ref.root in processes else {} for ref in refs}


def root_key(proc: Process) -> str:
    return digest_id(f"{proc.tty}:{proc.pid}:{proc.start}")


def identify(ref: PaneRef, processes: dict[int, Process]) -> Identity | Absent | Unknown:
    if ref.dead:
        return Absent("dead")
    root = processes.get(ref.root)
    if not root:
        return Unknown("inaccessible")
    if root.state in "ZX":
        return Absent("exited")
    try:
        tty = os.path.basename(ref.tty) if sys.platform == "darwin" else str(os.stat(ref.tty).st_rdev)
    except OSError:
        return Unknown("tty-unavailable")
    if root.tty != tty or root.foreground <= 0:
        return Unknown("tty-mismatch")
    stopped = None
    ambiguous = False
    for proc in processes.values():
        if proc.tty != tty or proc.state in "ZX":
            continue
        if proc.group != root.foreground and proc.state not in "Tt":
            continue
        if not proc.kind and not proc.headless and VERSION.fullmatch(proc.name):
            ambiguous = True
        node = proc
        owner = None
        visited = set()
        while node.pid not in visited and node.tty == tty:
            visited.add(node.pid)
            if node.kind and node.state not in "ZX":
                owner = node
            if node.pid == root.pid or node.parent not in processes:
                break
            node = processes[node.parent]
        if node.pid != root.pid or not owner or not owner.kind:
            continue
        token = digest_id(root_key(root) + root_key(owner))
        identity = Identity(owner.kind, token, owner.pid, owner.group, owner.evidence,
                            owner.state in "Tt")
        if identity.stopped:
            stopped = identity
        elif proc.group == root.foreground:
            return identity
    if ambiguous and not stopped:
        return Unknown("unverified-launcher")
    return stopped or Absent("no-foreground-agent")


def reporter(ref: PaneRef, kind: Kind, timeout: float) -> Identity | None:
    deadline = time.monotonic() + timeout
    processes = bsd_snapshot(timeout, tty=ref.tty) if sys.platform == "darwin" else {}
    pid = os.getppid()
    if sys.platform == "darwin" and pid not in processes:
        # A hook launched in its own session has no controlling terminal.
        processes = bsd_snapshot(deadline - time.monotonic())
    chain = {}
    for _ in range(32):
        if pid <= 1 or pid in chain:
            return None
        proc = (processes.get(pid) if sys.platform == "darwin"
                else linux_process(Path("/proc") / str(pid)))
        if not proc or proc.headless or proc.state in "ZXtT":
            return None
        chain[pid] = proc
        if pid == ref.root:
            break
        pid = proc.parent
    owner = identify(ref, chain)
    if not isinstance(owner, Identity) or owner.kind != kind:
        return None
    root = chain[ref.root]
    if owner.group != root.foreground:
        return None
    for proc in chain.values():
        if proc.pid == owner.pid:
            return owner
        if proc.kind or VERSION.fullmatch(proc.name) or proc.tty not in (root.tty, "??", "0"):
            return None
    return None
