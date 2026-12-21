from __future__ import annotations

import fcntl
import os
import pty
import select
import shlex
import shutil
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/agent-monitor"


def eventually(check: Callable[[], object], timeout: float = 4) -> None:
    end = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= end:
            raise AssertionError("condition did not become true")
        time.sleep(0.04)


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
        self.read()

    def read(self, timeout: float = 0.1) -> bytes:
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
            if time.monotonic() > deadline:
                break
        return bytes(output)

    def send(self, data: bytes) -> None:
        os.write(self.master, data)

    def close(self) -> None:
        os.close(self.master)
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(timeout=3)


class Scratch:
    def __init__(self, *, socket_name: str = "sock,et '1") -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.socket = str(self.home / socket_name)
        self.env = dict(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"),
                        PATH=os.environ["PATH"], SHELL="/bin/sh", TERM="xterm-256color",
                        LC_ALL="C.UTF-8")
        self.cmd = ["tmux", "-N", "-S", self.socket]
        self.clients: list[Terminal] = []

    def start(self, command: str | None = "sleep 600", config: str = "/dev/null") -> None:
        args = ["tmux", "-S", self.socket, "-f", config, "new-session", "-d", "-s", "first"]
        if command is not None:
            args.append(command)
        subprocess.run(args, env=self.env, check=True, timeout=8)

    def run(self, *args: str) -> str:
        return subprocess.run([*self.cmd, *args], env=self.env, text=True, check=True,
                              stdout=subprocess.PIPE, timeout=5).stdout.rstrip("\n")

    def cli(self, *args: str) -> str:
        return subprocess.run([str(CLI), "-S", self.socket, *args], env=self.env,
                              text=True, check=True, stdout=subprocess.PIPE, timeout=8).stdout.strip()

    def attach(self, session: str = "first") -> Terminal:
        client = Terminal(self, session)
        self.clients.append(client)
        return client

    def agent(self, kind: str, screen: str, target: str = "%0") -> Path:
        executable = self.home / kind
        shutil.copyfile(ROOT / "tests/fixture.py", executable)
        executable.chmod(0o700)
        frame = self.home / target
        frame.write_text(screen)
        self.run("respawn-pane", "-k", "-t", target,
                 "exec " + shlex.join([str(executable), str(frame)]))
        eventually(lambda: screen.splitlines()[0] in self.run("capture-pane", "-pt", target))
        return frame

    def close(self) -> None:
        for client in self.clients:
            client.close()
        subprocess.run([*self.cmd, "kill-server"], env=self.env, stderr=subprocess.DEVNULL,
                       timeout=3, check=False)
        self.tmp.cleanup()


class TmuxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.s = Scratch()
        self.addCleanup(self.s.close)
        self.s.start()

IDLE = "› Ask anything\n? for shortcuts"
WORK = "• Working (1s • esc to interrupt)\n" + IDLE
WAIT = ("Would you like to run the following command?\n› 1. Yes, proceed (y)\n"
        "  2. No (esc)\nPress enter to confirm or esc to cancel")
CLAUDE = "Do you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel"
