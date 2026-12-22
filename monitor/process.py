import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

from . import darwin
from .agents import AGENTS
from .codec import digest_id
from .model import Absent, Identity, Kind, PaneRef, Unknown

NAMES = {kind.value: kind for kind in Kind}
INTERPRETER = re.compile(r"(?:python(?:3(?:\.\d+)?)?|node|bash|dash|sh|zsh)")
VERSION = re.compile(r"\d+\.\d+\.\d+")
INFORMATIONAL = {"--version", "-V", "-h", "--help"}
UNREADABLE = "unreadable"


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


def is_interpreter(name: str) -> bool:
    return bool(INTERPRETER.fullmatch(name)) or (sys.platform == "darwin" and name == "Python")


def is_candidate(name: str) -> bool:
    return name in NAMES or is_interpreter(name) or bool(VERSION.fullmatch(name))


def native_kind(pid: int, name: str) -> Kind | None:
    if sys.platform == "darwin" and VERSION.fullmatch(name):
        executable = darwin.executable(pid)
        for kind, agent in AGENTS.items():
            if agent.VERSIONED_DIR and executable == Path.home() / agent.VERSIONED_DIR / name:
                return kind
    return NAMES.get(name)


def agent_launch(pid: int, name: str, args: list[str]) -> tuple[Kind, str, list[str]] | None:
    if not args:
        return None
    name = os.path.basename(name)
    if is_interpreter(name):
        if len(args) < 2 or args[1].startswith("-"):
            return None
        kind = NAMES.get(os.path.basename(args[1]).removesuffix(".js"))
        return (kind, "script", args[2:]) if kind else None
    kind = native_kind(pid, name)
    return (kind, "native", args[1:]) if kind else None


def recognize(proc: Process, args: list[str]) -> Process:
    launch = agent_launch(proc.pid, proc.name, args)
    if not launch:
        return proc
    kind, evidence, flags = launch
    if INFORMATIONAL.intersection(flags) or AGENTS[kind].is_headless(flags):
        return replace(proc, headless=True)
    return replace(proc, kind=kind, evidence=evidence)


def linux_stat(base: Path) -> Process:
    if base.stat().st_uid != os.getuid():
        raise PermissionError("different user")
    return parse_stat((base / "stat").read_text(errors="replace"))


def linux_arguments(base: Path) -> list[str]:
    with (base / "cmdline").open("rb") as command:
        raw = command.read(32769)
    if len(raw) > 32768:
        raise PermissionError("incomplete arguments")
    return os.fsdecode(raw).rstrip("\0").split("\0")


def linux_process(base: Path) -> Process:
    proc = linux_stat(base)
    if proc.state not in "ZX" and is_candidate(proc.name):
        proc = recognize(proc, linux_arguments(base))
    return proc


def hook_process(pid: int) -> tuple[str, int, list[str]] | None:
    if sys.platform == "darwin":
        info = darwin.info(pid)
        if not info or info.ruid != os.getuid() or not is_candidate(info.name):
            return None
        args = darwin.arguments(pid)
        current = darwin.info(pid)
        if not args or not current or current.start != info.start:
            return None
        return info.name, info.parent, args
    base = Path("/proc") / str(pid)
    proc = linux_stat(base)
    # Linux reports the script name for an exec through its shebang.
    if proc.name != "agent-monitor" and not is_candidate(proc.name):
        return None
    args = linux_arguments(base)
    if not args or linux_stat(base).start != proc.start:
        return None
    return proc.name, proc.parent, args


def launch_flags(pid: int) -> list[str]:
    try:
        launched = hook_process(pid)
        agent = agent_launch(pid, launched[0], launched[2]) if launched else None
    except OSError, ValueError, IndexError:
        return []
    return agent[2] if agent else []


def hook_flags(kind: Kind) -> list[str]:
    """Look through at most two command wrappers. Unknown launches keep alerts enabled."""
    try:
        # bin/agent-monitor stays alive to swallow hook failures.
        launcher = hook_process(os.getppid())
        if not launcher or launcher[2][2:3] != ["--am-hook"]:
            return []
        pid = launcher[1]
        for _ in range(3):
            caller = hook_process(pid)
            if not caller:
                break
            name, parent, args = caller
            launch = agent_launch(pid, name, args)
            if launch:
                agent, _, flags = launch
                return flags if agent == kind else []
            if not is_interpreter(name) or len(args) < 2 or args[1] not in ("-c", "-lc"):
                break
            pid = parent
    except OSError, ValueError, IndexError:
        pass
    return []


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


def start_text(seconds: int) -> str:
    """Match the lstart column of ps in UTC with runs of spaces collapsed."""
    return " ".join(time.asctime(time.gmtime(seconds)).split())


def with_arguments(proc: Process) -> Process | None:
    """Return None if the process exited or its PID now belongs to another one."""
    if proc.state in "ZX" or not is_candidate(proc.name):
        return proc
    args = darwin.arguments(proc.pid)
    current = darwin.info(proc.pid)
    if not current or start_text(current.start) != proc.start:
        return None
    return replace(proc, evidence=UNREADABLE) if args is None else recognize(proc, args)


def darwin_process(pid: int, tty: str) -> Process | None:
    info = darwin.info(pid)
    if not info or info.ruid != os.getuid():
        return None
    if info.device == os.stat(tty).st_rdev:
        terminal = os.path.basename(tty)
    else:
        terminal = "??" if info.device == darwin.NO_DEVICE else str(info.device)
    state = "T" if info.status == darwin.STOPPED else "S"
    return with_arguments(Process(pid, info.parent, info.group, terminal, info.foreground, state,
                                  start_text(info.start), info.name))


def bsd_snapshot(timeout: float = 0.3, *, tty: str | None = None) -> dict[int, Process]:
    uid = str(os.getuid())
    # Darwin combines -U and -t by union. Filter the terminal selection by real UID below.
    selection = ["-t", tty] if tty else ["-U", uid]
    fmt = "ruid=,pid=,ppid=,pgid=,tpgid=,tty=,state=,lstart=,ucomm="
    output = subprocess.run(["ps", *selection, "-o", fmt],
                            check=True, capture_output=True, env=dict(os.environ, LC_ALL="C", TZ="UTC0"),
                            timeout=timeout).stdout.decode("utf-8", "replace")
    result = {}
    for line in output.splitlines():
        fields = line.split(None, 12)
        if len(fields) != 13 or fields[0] != uid:
            continue
        fields = fields[1:]
        pid, parent, group, foreground, tty, state = fields[:6]
        proc = with_arguments(Process(int(pid), int(parent), int(group), tty, int(foreground),
                                      state[0], " ".join(fields[6:11]), fields[11].rstrip()))
        if proc:
            result[proc.pid] = proc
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
        if not proc.kind and not proc.headless and (proc.evidence == UNREADABLE or VERSION.fullmatch(proc.name)):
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


def reporter(ref: PaneRef, kind: Kind) -> Identity | None:
    """Walk only the caller's ancestors. A hook in its own session has no controlling terminal."""
    pid = os.getppid()
    chain = {}
    for _ in range(32):
        if pid <= 1 or pid in chain:
            return None
        proc = (darwin_process(pid, ref.tty) if sys.platform == "darwin"
                else linux_process(Path("/proc") / str(pid)))
        if not proc or proc.headless or proc.evidence == UNREADABLE or proc.state in "ZXtT":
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
