import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

from . import install, inventory, schedule
from .tmux import Server, TmuxError


def require(check: Callable[[], bool], name: str, seconds: float = 4) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            raise TmuxError(f"probe failed: {name}")
        time.sleep(0.08)


def check_backend(server: Server, pane: str) -> str:
    install.install(server)
    server = Server.connect(server.socket)
    backend = server.call("show", "-sv", "@am_backend")
    require(lambda: bool(server.call("show", "-sqv", "@am_last_scan")), "initial scan")
    if backend == "monitor":
        sessions = server.call(*schedule.SESSIONS).splitlines()
        if len(sessions) != 1 or install.monitor_issues(server, sessions):
            raise TmuxError("probe failed: session monitor registration")

        def settled() -> bool:
            with server.writer():
                return server.call("display", "-pt", pane, "#{@am_follow}:#{@am_queued}:#{@am_ignore}") == "::1"

        # Only an event scan should restore the ignored shell before the next periodic scan.
        require(settled, "initial follow-up")
        status = "#{pane_output_generation}:#{@am_periodic}:#{@am_ignore}"
        before, ticket, _ = server.call("display", "-pt", pane, status, ";", "set", "-pu", "-t", pane, "@am_ignore",
                                        ";", "send-keys", "-t", pane, "Enter").split(":")

        def delivered() -> bool:
            generation, current, ignored = server.call("display", "-pt", pane, status).split(":")
            return generation.isdigit() and generation != before and current == ticket and ignored == "1"

        require(delivered, "output monitor delivery")
    elif backend == "poll":
        stamp = server.call("show", "-sv", "@am_last_scan")
        require(lambda: int(server.call("show", "-sv", "@am_last_scan")) > int(stamp),
                "polling recovery", schedule.interval(backend) + 2)
    else:
        raise TmuxError("probe failed: no scanner backend")
    return install.doctor(server)


def exercise(server: Server) -> str:
    refs = inventory.read(server)
    if len(refs) != 1:
        raise TmuxError("probe failed: pane inventory")
    work = refs[0]
    require(lambda: "ready" in server.viewport(work).text, "capture")
    server.call("set-hook", "-g", "after-split-window", "set -s @split delivered")
    side = server.call("split-window", "-hdfP", "-F", "#{pane_id}", "-l", "34", "-t", work.pane, "sleep 30")
    require(lambda: server.call("show", "-sqv", "@split") == "delivered", "split hook")
    if (server.call("display", "-p", "#{pane_id}") != work.pane or
            [(r.pane, r.width) for r in inventory.read(server)] != [(work.pane, work.width - 35), (side, 34)]):
        raise TmuxError("probe failed: split geometry or focus")
    server.call("kill-pane", "-t", side)
    return check_backend(server, work.pane)


def probe() -> str:
    with tempfile.TemporaryDirectory() as home:
        socket = str(Path(home) / "probe")
        env = dict(HOME=home, XDG_CONFIG_HOME=home, PATH=os.environ["PATH"],
                   SHELL="/bin/sh", TERM="xterm-256color", LC_ALL="C.UTF-8")
        try:
            subprocess.run(["tmux", "-S", socket, "-f", "/dev/null", "new-session", "-d",
                            "-x", "120", "-y", "30", "printf ready; while read word; do echo changed; done"],
                           env=env, check=True, timeout=5)
            server = Server.connect(socket)
            server.call("set", "-g", "@agent-monitor-python", sys.executable)
            return "isolated probe passed\n" + exercise(server)
        except subprocess.SubprocessError as error:
            raise TmuxError("probe failed: tmux startup") from error
        finally:
            try:
                subprocess.run(["tmux", "-N", "-S", socket, "kill-server"], env=env,
                               stderr=subprocess.DEVNULL, timeout=5)
            except subprocess.TimeoutExpired as error:
                raise TmuxError("probe failed: tmux cleanup") from error
