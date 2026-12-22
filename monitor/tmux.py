import fcntl
import hashlib
import os
import re
import selectors
import shutil
import stat
import subprocess
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace

from .model import MAX_FRAME, PaneRef

TIMEOUT = 0.3
TMUX = shutil.which("tmux") or "tmux"


class TmuxError(RuntimeError):
    pass


class StaleServer(TmuxError):
    pass


class TmuxTimeout(TmuxError):
    pass


def inherited() -> tuple[str, int]:
    fields = os.environ.get("TMUX", "").rsplit(",", 2)
    if len(fields) != 3 or not fields[1].isdigit() or (fields[2] != "-1" and not fields[2].isdigit()):
        return "", 0
    return fields[0], int(fields[1])


def bounded_read(cmd: list[str], limit: int, *, timeout: float = TIMEOUT) -> str:
    deadline = time.monotonic() + timeout
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        try:
            data = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise TmuxError("capture timeout")
                    block = os.read(proc.stdout.fileno(), min(16384, limit + 1 - len(data)))
                    if not block:
                        break
                    data.extend(block)
                    if len(data) > limit:
                        raise TmuxError("capture too large")
            if proc.wait(timeout=max(0, deadline - time.monotonic())):
                raise TmuxError("capture unavailable")
            return data.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            raise TmuxError("capture timeout") from None
        finally:
            if proc.poll() is None:
                proc.kill()


@dataclass(frozen=True)
class Server:
    socket: str
    pid: int
    version: str
    epoch: str
    deadline: float | None = None

    @classmethod
    def connect(cls, socket: str | None = None, *, deadline: float | None = None) -> Server:
        path, expected = inherited()
        if not socket and not path:
            raise TmuxError("run inside tmux or specify -S socket")
        provisional = cls(socket or path, 0, "", "", deadline)
        info = provisional.call("display-message", "-p", "#{pid} #{version} #{@am_epoch} #{socket_path}")
        pid, version, epoch, actual = info.split(" ", 3)
        if not socket and (int(pid) != expected or actual != path):
            raise TmuxError("stale TMUX server")
        match = re.match(r"(\d+)\.(\d+)", version)
        if not match or tuple(map(int, match.groups())) < (3, 7):
            raise TmuxError("agent-monitor needs tmux server 3.7 or newer")
        if not re.fullmatch(r"(?:[a-f0-9]{24})?", epoch):
            raise TmuxError("invalid monitor epoch")
        return cls(actual, int(pid), version, epoch, deadline)

    @property
    def cmd(self) -> list[str]:
        return [TMUX, "-N", "-S", self.socket]

    def within(self, seconds: float) -> Server:
        return replace(self, deadline=time.monotonic() + seconds)

    def timeout(self) -> float:
        if self.deadline is None:
            return TIMEOUT
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TmuxTimeout("report timeout")
        return remaining

    def call(self, *args: str) -> str:
        try:
            return subprocess.run([*self.cmd, *args], check=True, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=self.timeout()).stdout.decode(
                                      "utf-8", "replace").removesuffix("\n")
        except subprocess.TimeoutExpired:
            raise TmuxTimeout("tmux timeout") from None
        except subprocess.CalledProcessError as error:
            raise TmuxError(f"tmux {args[0]} failed ({error.returncode})") from None

    def current(self) -> bool:
        return self.call("display-message", "-p", "#{pid}:#{@am_epoch}") == f"{self.pid}:{self.epoch}"

    @property
    def guard(self) -> str:
        return "#{==:#{pid}:#{@am_epoch}," + f"{self.pid}:{self.epoch}" + "}"

    def publish(self, *commands: str, condition: str = "1") -> None:
        if commands:
            self.call("if-shell", "-F", "#{&&:" + self.guard + "," + condition + "}", " ; ".join(commands))

    def pane_write(self, ref: PaneRef, commands: list[str]) -> list[str]:
        root = "#{==:#{pane_pid}," + str(ref.root) + "}"
        return ["if-shell", "-F", "-t", ref.pane, "#{&&:" + self.guard + "," + root + "}",
                " ; ".join(commands)]

    def writer(self, *, inbox: bool = False) -> AbstractContextManager[int]:
        return self._lock("-inbox" if inbox else "")

    def alert_lock(self, *, shared: bool = False) -> AbstractContextManager[int]:
        return self._lock("-alerts", mode=fcntl.LOCK_SH if shared else fcntl.LOCK_EX)

    def save_lock(self) -> AbstractContextManager[int]:
        return self._lock("-save", nonblocking=True)

    def worker(self) -> AbstractContextManager[int]:
        return self._lock(f"-worker-{self.epoch}", nonblocking=True)

    @contextmanager
    def _lock(self, suffix: str, *, mode: int = fcntl.LOCK_EX, nonblocking: bool = False) -> Iterator[int]:
        directory = f"/tmp/tmux-agent-monitor-{os.getuid()}"
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(directory)
        if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise TmuxError("unsafe monitor lock directory")
        key = hashlib.sha256(os.fsencode(self.socket)).hexdigest()
        path = f"{directory}/{key}-{self.pid}{suffix}"
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode != stat.S_IFREG | 0o600 or info.st_nlink != 1:
                raise TmuxError("unsafe monitor lock file")
            if nonblocking:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
            elif self.deadline is None:
                fcntl.flock(fd, mode)
            else:
                while True:
                    self.timeout()
                    try:
                        fcntl.flock(fd, mode | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        time.sleep(0.002)
            if not self.current():
                raise StaleServer("server or installation changed")
            yield fd
        finally:
            os.close(fd)

    def preview(self, ref: PaneRef) -> str:
        capture = [*self.cmd, "capture-pane", "-p", "-t", ref.pane, "-S", str(max(0, ref.height - 20))]
        text = bounded_read(capture, MAX_FRAME, timeout=min(TIMEOUT, self.timeout()))
        return "\n".join(text.splitlines()[-20:])
