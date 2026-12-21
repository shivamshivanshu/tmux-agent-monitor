from __future__ import annotations

import base64
import binascii
import os
import subprocess
import time
import unicodedata

from .model import Alias, Row
from .navigate import live_ref
from .tmux import Server, TmuxError


DETACHED_HEAD = 1
CACHE_SECONDS = 5


def cells(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def clip(text: str, width: int) -> str:
    out = []
    for ch in text:
        if not ch.isprintable():
            continue
        width -= cells(ch)
        if width < 0:
            break
        out.append(ch)
    return "".join(out)


def ellipsize(text: str, width: int) -> str:
    if width <= 0:
        return ""
    shown = clip(text, width)
    return shown if shown == text else clip(shown, width - 1) + "…"


def save(server: Server, row: Row, text: str) -> None:
    if text != clip(text, 48) or len(text) > 128:
        raise TmuxError("label must fit 48 cells without controls")
    with server.writer():
        ref = live_ref(server, row)
        if text.strip():
            token = base64.urlsafe_b64encode(text.encode()).decode()
            command = f"set -pt {ref.pane} @am_label {row.state.label_prefix}{token}"
        else:
            command = f"set -pu -t {ref.pane} @am_label"
        server.call(*server.pane_write(ref, [command]))


def custom(row: Row) -> str:
    prefix = row.state.label_prefix
    if row.ref.label.startswith(prefix) and len(row.ref.label) < 1024:
        try:
            return clip(base64.urlsafe_b64decode(row.ref.label[len(prefix):]).decode(), 48)
        except (ValueError, binascii.Error):
            pass
    return ""


def project(path: str) -> str:
    for args in (["symbolic-ref", "--quiet", "--short", "HEAD"], ["rev-parse", "--short", "HEAD"]):
        try:
            result = subprocess.run(["git", "--no-optional-locks", "-C", path, *args],
                                    check=True, capture_output=True, timeout=0.15,
                                    env={"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
                                         "GIT_CONFIG_GLOBAL": os.devnull})
            return ellipsize(os.path.basename(path) + " " + result.stdout.decode().strip(), 48)
        except subprocess.CalledProcessError as error:
            if error.returncode != DETACHED_HEAD:
                break
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            break
    return ""


class Labels:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.expires = time.monotonic() + CACHE_SECONDS
        self.projects: dict[str, str] = {}
        self.paths: dict[tuple[str, str], str] = {}
        self.sessions: dict[str, str] = {}

    def prepare(self, rows: list[Row]) -> None:
        if all(row.key in self.paths and all(a.session in self.sessions for a in row.ref.aliases)
               for row in rows):
            return
        # A newline in a directory name must never create a second pane record.
        fmt = ("#{pane_id}\t#{pane_pid}\t#{session_id}\t"
               "#{?#{m/r:[[:cntrl:]],#{session_name}},,#{session_name}}\t"
               "#{?#{m/r:[[:cntrl:]],#{pane_current_path}},,#{pane_current_path}}")
        output = self.server.call("list-panes", "-a", "-f", "#{?@am_record,1,0}", "-F", fmt)
        keys = {(row.ref.pane, str(row.ref.root)): row.key for row in rows}
        for line in output.split("\n"):
            fields = line.split("\t")
            if len(fields) != 5:
                continue
            pane, pid, sid, name, path = fields
            key = keys.get((pane, pid))
            if key:
                self.paths.setdefault(key, path)
                self.sessions.setdefault(sid, ellipsize(name, 24) or sid)

    def session(self, sid: str) -> str:
        return self.sessions.get(sid, sid)

    def name(self, row: Row, alias: Alias) -> str:
        label = custom(row)
        if label:
            return label
        path = self.paths.get(row.key, "")
        if path not in self.projects:
            self.projects[path] = project(path) if os.path.isabs(path) else ""
        return self.projects[path] or f"{self.session(alias.session)}:{alias.index}"
