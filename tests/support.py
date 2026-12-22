import errno
import fcntl
import json
import os
import pty
import select
import shlex
import shutil
import socket
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from collections.abc import Callable
from pathlib import Path

from monitor import codec, inventory, process, report, schedule
from monitor.model import Event, Hint, Identity, WaitReason
from monitor.tmux import TMUX, Server

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/agent-monitor"


def eventually[T](check: Callable[[], T], timeout: float = 4) -> T:
    end = time.monotonic() + timeout
    while not (value := check()):
        if time.monotonic() >= end:
            raise AssertionError(f"{check!r} still returned {value!r} after {timeout:g}s")
        time.sleep(0.04)
    return value


def hook_command(kind: str, event: str) -> str:
    hooks = json.loads((ROOT / "plugins" / kind / "hooks/hooks.json").read_text())["hooks"]
    return hooks[event][0]["hooks"][0]["command"]


class Terminal:
    def __init__(self, server: Scratch, session: str) -> None:
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 35, 120, 0, 0))
        self.name = os.ttyname(slave)
        self.proc = subprocess.Popen(
            [*server.cmd, "attach", "-t", session], stdin=slave, stdout=slave,
            stderr=slave, env=server.env, start_new_session=True,
        )
        os.close(slave)

    def read(self, timeout: float = 0.1, *, until: bytes = b"") -> bytes:
        output = bytearray()
        deadline = time.monotonic() + timeout
        while select.select([self.master], [], [], max(0, deadline - time.monotonic()))[0]:
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                break
            if not chunk:
                break
            output.extend(chunk)
            if until:
                if until in output:
                    return bytes(output)
                del output[:-65536]
            if time.monotonic() > deadline:
                break
        if until:
            raise AssertionError(f"Missing {until!r} within {timeout:g}s, tail {bytes(output[-256:])!r}")
        return bytes(output)

    def read_until(self, marker: bytes, timeout: float = 4) -> bytes:
        return self.read(timeout, until=marker)

    def send(self, data: bytes) -> None:
        os.write(self.master, data)

    def close(self) -> None:
        os.close(self.master)
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(timeout=3)


def start_reaper(server: list[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(["/bin/sh", "-c", 'read -r _; exec "$@"', "sh", *server, "kill-server"],
                            env=env, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            start_new_session=True)


class Scratch:
    def __init__(self, *, socket_name: str = "sock,et '1") -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.socket = str(self.home / socket_name)
        self.env = dict(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"),
                        PATH=os.environ["PATH"], SHELL="/bin/sh", TERM="xterm-256color",
                        LC_ALL="C.UTF-8")
        self.cmd = [TMUX, "-N", "-S", self.socket]
        self.clients: list[Terminal] = []
        self.reaper = start_reaper(self.cmd, self.env)

    def start(self, command: str | None = "sleep 600", config: str = "/dev/null") -> None:
        args = [TMUX, "-S", self.socket, "-f", config, "new-session", "-d", "-s", "first"]
        if command is not None:
            args.append(command)
        subprocess.run(args, env=self.env, check=True, timeout=8)

    def close_clients(self) -> None:
        while self.clients:
            self.clients.pop().close()

    def stop(self) -> None:
        def socket_reusable() -> bool:
            # tmux rejects sessions while draining jobs, but still accepts connections.
            with socket.socket(socket.AF_UNIX) as probe:
                probe.setblocking(False)
                return probe.connect_ex(self.socket) in (errno.ENOENT, errno.ECONNREFUSED)

        self.close_clients()
        self.run("kill-server")
        eventually(socket_reusable)

    def run(self, *args: str) -> str:
        return subprocess.run([*self.cmd, *args], env=self.env, text=True, check=True,
                              stdout=subprocess.PIPE, timeout=5).stdout.rstrip("\n")

    def cli(self, *args: str) -> str:
        return subprocess.run([str(CLI), "-S", self.socket, *args], env=self.env,
                              text=True, check=True, stdout=subprocess.PIPE, timeout=8).stdout.strip()

    def attach(self, session: str = "first") -> Terminal:
        client = Terminal(self, session)
        self.clients.append(client)
        eventually(lambda: client.name in self.run("list-clients", "-F", "#{client_name}").splitlines())
        return client

    def wait_for_bootstrap(self) -> None:
        status = "#{?@am_last_scan,scanned,}:#{?@am_due,armed,}:#{@am_follow}:#{@am_queued}"
        eventually(lambda: self.run("display", "-p", status) == "scanned:armed::")

    def panel(self) -> str:
        return self.run("list-panes", "-f", "#{m:* panel *,#{pane_start_command}}", "-F", "#{pane_id}")

    def capture_until(self, pane: str, *markers: str) -> str:
        def matching() -> str:
            screen = self.run("capture-pane", "-pt", pane)
            return screen if all(marker in screen for marker in markers) else ""

        return eventually(matching)

    def respawn_agent(self, pane: str, *args: str, ready: str, cwd: Path | None = None) -> None:
        command = shlex.join(["cd", str(cwd or self.home)]) + " && stty -echo && exec " + shlex.join(args)
        self.run("respawn-pane", "-kt", pane, command)
        self.capture_until(pane, ready)

    def dispatch(self, pane: str, command: str) -> Path:
        done = self.home / (pane + ".done")
        done.unlink(missing_ok=True)
        self.run("send-keys", "-t", pane, "-l", command)
        self.run("send-keys", "-t", pane, "Enter")
        return done

    def agent(self, kind: str, screen: str, target: str = "%0") -> Path:
        executable = self.home / kind
        shutil.copyfile(ROOT / "tests/fixture.py", executable)
        executable.chmod(0o700)
        frame = self.home / target
        frame.write_text(screen)
        self.run("respawn-pane", "-k", "-t", target,
                 "exec " + shlex.join([str(executable), str(frame)]))
        self.capture_until(target, screen.splitlines()[0])
        return frame

    def enqueue(self, event: Event, pane: str = "%0", *, turn: str = "1", wake: bool = False) -> str:
        server = Server.connect(self.socket)
        with server.writer(inbox=True):
            ref = inventory.read_pane(server, pane)
            assert ref and server.epoch
            owner = process.identify(ref, process.snapshot([ref]))
            assert isinstance(owner, Identity), owner
            prior = codec.decode(ref.record)
            inbox = report.pending(ref.inbox, owner, prior)
            reason = {Event.REQUEST: WaitReason.APPROVAL, Event.NOTIFY: WaitReason.PERMISSION}.get(event)
            new = Hint(owner.fingerprint, owner.kind, time.monotonic_ns(), event,
                       codec.digest_id("session"), codec.digest_id(turn), reason=reason)
            hint = report.merge(prior, inbox, new)
            assert hint, (prior, inbox, new)
            token = codec.encode_hint(hint)
            commands = [f"set -pt {pane} @am_inbox {token}"]
            if wake:
                commands.append(schedule.dispatch(server))
            server.call(*server.pane_write(ref, commands))
            return token

    def close(self) -> None:
        self.close_clients()
        self.reaper.communicate(timeout=3)
        self.tmp.cleanup()


class TmuxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.s = Scratch()
        self.addCleanup(self.s.close)
        self.s.start()
