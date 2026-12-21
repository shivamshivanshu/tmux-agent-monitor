from __future__ import annotations

import os
import subprocess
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


def check_backend(server: Server, session: str, pane: str) -> str:
    install.install(server)
    server = Server.connect(server.socket)
    backend = server.call("show", "-sv", "@am_backend")
    require(lambda: bool(server.call("show", "-sqv", "@am_last_scan")), "initial scan")
    if backend == "monitor":
        if install.missing_monitors(server, [session]):
            raise TmuxError("probe failed: session monitor registration")
        generation = "#{W:#{P:#{pane_output_generation}}}"
        server.call("set-hook", "-t", session, "-B", "@probe::" + generation,
                    f"set -sF @delivered '{generation}'")
        before = server.call("display", "-p", generation)

        def delivered() -> bool:
            value = server.call("show", "-sqv", "@delivered")
            if value and value != before:
                return True
            server.call("send-keys", "-t", pane, "Enter")
            return False

        require(delivered, "output monitor delivery")
    elif backend == "poll":
        ticket = server.call("show", "-sqv", "@am_periodic")
        require(lambda: server.call("show", "-sqv", "@am_periodic") not in ("", ticket),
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
    return check_backend(server, work.aliases[0].session, work.pane)


def probe() -> str:
    with tempfile.TemporaryDirectory() as home:
        socket = str(Path(home) / "probe")
        env = dict(HOME=home, XDG_CONFIG_HOME=home, PATH=os.environ["PATH"],
                   SHELL="/bin/sh", TERM="xterm-256color", LC_ALL="C.UTF-8")
        try:
            subprocess.run(["tmux", "-S", socket, "-f", "/dev/null", "new-session", "-d",
                            "-x", "120", "-y", "30", "printf ready; while read word; do echo changed; done"],
                           env=env, check=True, timeout=5)
            return "isolated probe passed\n" + exercise(Server.connect(socket))
        except subprocess.SubprocessError as error:
            raise TmuxError("probe failed: tmux startup") from error
        finally:
            try:
                subprocess.run(["tmux", "-N", "-S", socket, "kill-server"], env=env,
                               stderr=subprocess.DEVNULL, timeout=5)
            except subprocess.TimeoutExpired as error:
                raise TmuxError("probe failed: tmux cleanup") from error
