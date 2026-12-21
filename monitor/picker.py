from __future__ import annotations

import curses
import os
import time
from dataclasses import dataclass

from . import inventory, labels, navigate, schedule
from .install import setting
from .inventory import Client
from .model import Alias, Phase, Row
from .tmux import Server, TmuxError


@dataclass(frozen=True)
class Item:
    row: Row
    alias: Alias
    name: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (*self.row.key, self.alias.session)

    @property
    def status(self) -> str:
        return {"W": "WAIT", "D": "DONE", "R": "RUN"}.get(
            self.row.state.mark, self.row.state.phase.value.upper())


def preview(server: Server, row: Row) -> str:
    ref = navigate.live_ref(server, row)
    text = server.viewport(ref, preview=True).text
    navigate.live_ref(server, row)
    return "\n".join(labels.clip(line, ref.width) for line in text.splitlines())


def prefix_byte(prefix: str) -> str:
    if len(prefix) == 3 and prefix.startswith("C-") and prefix[-1].isalpha():
        return chr(ord(prefix[-1].upper()) & 31)
    return prefix if len(prefix) == 1 else ""


class Picker:
    def __init__(self, server: Server, client: Client, mode: str) -> None:
        self.server = server
        self.client = client
        self.mode = mode
        self.labels = labels.Labels(server)
        self.items: list[Item] = []
        self.selected: Item | None = None
        self.first = True
        self.group = False
        self.peek = mode == "peek"
        self.edit = "name" if mode == "label" else ""
        self.query = ""
        self.text = ""
        self.frame = ""
        self.help = False
        self.prefix = server.call("show", "-v", "-t", client.session, "prefix") or server.call("show", "-gv", "prefix")
        self.side = setting(server, "key-side", "B")
        self.toggle = False
        self.next_read = 0.0
        self.groups: dict[str, str] = {}

    def refresh(self) -> None:
        if self.mode != "session":
            navigate.verify_client(self.server, self.client)
        if time.monotonic() >= self.labels.expires:
            self.labels = labels.Labels(self.server)
        rows = sorted(inventory.rows(self.server), key=navigate.priority)
        items = []
        for row in rows:
            if self.peek and row.state.phase in (Phase.UNKNOWN, Phase.SUSPENDED):
                continue
            if self.mode == "label" and row.ref.pane != self.client.pane:
                continue
            aliases = (navigate.preferred(row.ref, self.client),)
            if self.group and not self.peek:
                aliases = row.ref.aliases
            elif self.peek and self.selected and self.selected.row.key == row.key:
                aliases = tuple(a for a in row.ref.aliases if a.session == self.selected.alias.session)
            for alias in aliases:
                name = self.labels.name(row, alias)
                if self.group and not self.peek and not name.startswith(self.labels.session(alias.session) + ":"):
                    name = self.labels.session(alias.session) + " " + name
                if self.query.casefold() in (name + " " + row.state.kind.value).casefold():
                    items.append(Item(row, alias, name))
        if self.group and not self.peek:
            items.sort(key=lambda item: int(item.alias.session[1:]))
            marks: dict[str, list[str]] = {}
            for item in items:
                marks.setdefault(item.alias.session, []).append(item.row.state.mark)
            self.groups = {sid: " ".join(f"{m}{values.count(m)}" for m in "WDR" if m in values)
                           for sid, values in marks.items()}
        self.items = items
        if self.first and items:
            self.first = False
            self.selected = items[0]
            if self.peek:
                self.selected = next((i for i in items if i.row.ref.pane != self.client.pane), items[0])
        elif self.selected:
            self.selected = next((i for i in items if i.key == self.selected.key), None)
        self.frame = ""
        if self.peek and self.selected:
            try:
                self.frame = preview(self.server, self.selected.row)
            except TmuxError:
                self.selected = None
        self.next_read = time.monotonic() + 0.5

    def move(self, direction: int) -> None:
        if self.items:
            index = self.items.index(self.selected) if self.selected else (-1 if direction == 1 else 0)
            self.selected = self.items[(index + direction) % len(self.items)]
            self.frame = ""

    def draw(self, win: curses.window) -> None:
        height, width = win.getmaxyx()
        win.erase()

        def line(y: int, text: str, style: int = 0) -> None:
            if 0 <= y < height:
                try:
                    win.addstr(y, 0, labels.clip(text, width - 1), style)
                except curses.error:
                    pass

        subtitle = "Preview" if self.peek else "Sessions" if self.group else "Agents"
        if self.group and self.selected and not self.peek:
            sid = self.selected.alias.session
            subtitle = self.labels.session(sid) + " " + self.groups.get(sid, "")
        line(0, f" {subtitle}  {len(self.items)}  {self.query}", curses.A_BOLD)
        if self.help:
            for i, text in enumerate(("j/k ↑↓  move", "/  filter     Tab  group", "v  preview    n  name",
                                      "Enter  jump", "Esc/q  cancel", "?  close help")):
                line(i + 2, " " + text)
        elif not self.items:
            line(2, " No matching agents")
        elif self.peek:
            if self.selected:
                line(1, " " + self.selected.name, curses.A_REVERSE)
                for i, text in enumerate(self.frame.splitlines()[-max(1, height - 4):]):
                    line(2 + i, text)
            else:
                line(2, " Select another agent")
        else:
            size = max(1, height - 3)
            index = self.items.index(self.selected) if self.selected else 0
            offset = max(0, index - size + 1)
            for y, item in enumerate(self.items[offset:offset + size], 1):
                state = item.row.state
                position = f"{item.alias.index}.{item.row.ref.index}"
                age = f"{max(0, int(time.time() - state.since))}s " if width >= 60 else ""
                text = f" {item.status:4} {age}{state.kind.value:6} {position} {item.name}"
                line(y, text, curses.A_REVERSE if item == self.selected else 0)
        footer = " j/k  Enter  ?  Esc"
        if self.mode == "side":
            footer = f" {self.prefix} {self.side} close   ? help"
        if self.edit:
            footer = " Name: " + self.text if self.edit == "name" else " /" + self.query
        line(height - 1, footer, curses.A_DIM)
        win.refresh()

    def key(self, key: str | int) -> bool:
        if self.mode == "side":
            if self.toggle:
                self.toggle = False
                if key == self.side:
                    return True
            if key == prefix_byte(self.prefix):
                self.toggle = True
                return False
        enter = key in ("\n", "\r", curses.KEY_ENTER)
        if self.edit:
            if enter or key == "\x1b":
                if enter and self.edit == "name" and self.selected:
                    labels.save(self.server, self.selected.row, self.text)
                if self.mode == "label":
                    return True
                self.edit = ""
                self.next_read = 0
            else:
                value = self.text if self.edit == "name" else self.query
                if key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    value = value[:-1]
                elif isinstance(key, str) and key.isprintable():
                    value = labels.clip(value + key, 48)
                if self.edit == "name":
                    self.text = value
                else:
                    self.query = value
                    self.first = True
                    self.next_read = 0
            return False
        if self.help:
            self.help = False
        elif key in ("q", "\x1b"):
            if not self.peek or self.mode == "peek":
                return True
            self.peek = False
            self.next_read = 0
        elif enter and self.selected:
            navigate.jump(self.server, self.client, self.selected.row, self.selected.alias)
            return self.mode != "session"
        elif key in ("j", curses.KEY_DOWN, "k", curses.KEY_UP):
            self.move(1 if key in ("j", curses.KEY_DOWN) else -1)
        elif key == "?":
            self.help = True
        elif not self.peek:
            if key == "\t":
                self.group = not self.group
                self.next_read = 0
            elif key == "v" and self.selected:
                self.peek = True
                self.next_read = 0
            elif key == "/":
                self.edit = "filter"
            elif key == "n" and self.selected:
                self.edit = "name"
                self.text = ""
        return False

    def read_key(self, win: curses.window) -> str | int | None:
        if time.monotonic() >= self.next_read:
            self.refresh()
        self.draw(win)
        win.timeout(max(1, int((self.next_read - time.monotonic()) * 1000)))
        try:
            return win.get_wch()
        except curses.error:
            return None

    def loop(self, win: curses.window) -> None:
        curses.curs_set(0)
        curses.set_escdelay(25)
        while True:
            key = self.read_key(win)
            if key is not None and self.key(key):
                return


def run(server: Server, client: Client, mode: str) -> None:
    token = "@am_picker_" + client.key
    with server.writer():
        navigate.verify_client(server, client)
        server.publish(f"set -s {token} {os.getpid()}")
    try:
        curses.wrapper(Picker(server, client, mode).loop)
    finally:
        with server.writer():
            if server.call("show", "-sqv", token) == str(os.getpid()):
                server.publish("set -su " + token)
                server.call("run-shell", "-b", schedule.callback(server, "scan event"))
