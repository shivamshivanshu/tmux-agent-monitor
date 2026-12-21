from __future__ import annotations

import curses
import os
import time
from collections import Counter
from dataclasses import dataclass

from . import inventory, labels, navigate, resume, schedule
from .install import setting
from .inventory import Client
from .model import Alias, Phase, Row, WaitReason
from .tmux import Server, TmuxError

UNKNOWN = {
    "overflow": "Screen too large",
    "incomplete": "Screen empty or incomplete",
    "viewer": "Viewing help or history",
    "partial-choice": "Incomplete dialog",
    "partial-prompt": "Incomplete prompt",
    "capture-unavailable": "Cannot read pane",
    "unverified": "Cannot verify process",
    "unavailable": "Process unavailable",
}
WAIT = {
    WaitReason.APPROVAL: "Waiting for approval",
    WaitReason.PERMISSION: "Waiting for permission",
    WaitReason.QUESTION: "Waiting for an answer",
}


# Some Python builds omit button 5 even when ncurses uses five bits per button.
WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 0)
if not WHEEL_DOWN and hasattr(curses, "mousemask") and curses.BUTTON2_PRESSED == curses.BUTTON1_PRESSED << 5:
    WHEEL_DOWN = curses.BUTTON4_PRESSED << 5


@dataclass(frozen=True)
class Mouse:
    row: int
    scroll: int = 0


def setup_screen() -> None:
    curses.curs_set(0)
    curses.set_escdelay(25)
    if not hasattr(curses, "mousemask"):
        return
    try:
        curses.mousemask(curses.BUTTON1_PRESSED | curses.BUTTON4_PRESSED | WHEEL_DOWN)
        curses.mouseinterval(0)
    except curses.error:
        pass


def palette() -> dict[str, int]:
    try:
        if not curses.has_colors():
            return {}
        curses.use_default_colors()
        colors = {"W": 203, "D": 71, "R": 172} if curses.COLORS >= 256 else {
            "W": curses.COLOR_RED, "D": curses.COLOR_GREEN, "R": curses.COLOR_YELLOW,
        }
        for pair, color in enumerate(colors.values(), 1):
            curses.init_pair(pair, color, -1)
        return {mark: curses.color_pair(pair) for pair, mark in enumerate(colors, 1)}
    except curses.error:
        return {}


def age(seconds: int) -> str:
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{max(0, seconds)}s"


@dataclass(frozen=True)
class Item:
    row: Row
    alias: Alias
    name: str

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (*self.row.key, self.alias.session, self.alias.window)

    @property
    def status(self) -> str:
        return {"W": "WAIT", "D": "DONE", "R": "RUN"}.get(
            self.row.state.mark, self.row.state.phase.value.upper())

    @property
    def detail(self) -> str:
        state = self.row.state
        if state.phase == Phase.WAITING:
            return WAIT.get(state.rule, "Waiting for input")
        if state.phase == Phase.UNKNOWN:
            return UNKNOWN.get(state.rule, "Unrecognized screen")
        return ""

    @property
    def position(self) -> str:
        return f"{self.alias.index}.{self.row.ref.index}"

    def line(self, width: int, now: float, shared: bool) -> str:
        state = self.row.state
        position = f"{self.alias.session}:{self.position}" if shared else self.position
        status = f" {self.status:4}"
        if width >= 54:
            reason = state.rule if state.mark == "W" and state.rule in WAIT else ""
            status += f" {reason:10}"
        elapsed = f" {age(int(now - state.since)):>3}"
        kind = f" {state.kind.value:6}"
        name_space = width - len(status + elapsed + position) - 2
        if name_space - len(kind) < 9:
            kind = ""
        if name_space < 5:
            elapsed = ""
        return f"{status}{elapsed}{kind} {position} {self.name}"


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
        self.visible: list[Item] = []
        self.resumable = mode == "wide" and resume.mode(server) != "off"
        self.saved: resume.Snapshot | None = None
        self.choice = 0
        self.selected: Item | None = None
        self.first = True
        self.group = False
        self.attention = False
        self.colors: dict[str, int] | None = None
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
            if self.attention and row.state.mark not in ("W", "D"):
                continue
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
                if self.group and not name.startswith(self.labels.session(alias.session) + ":"):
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
        if self.selected:
            self.selected = next((i for i in items if i.key == self.selected.key), None)
        if self.first and items:
            self.first = False
            self.selected = self.selected or items[0]
            if self.peek:
                self.selected = next((i for i in items if i.row.ref.pane != self.client.pane), items[0])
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
        self.visible = []
        if self.colors is None:
            self.colors = palette()

        def line(y: int, text: str, style: int = 0) -> None:
            if 0 <= y < height:
                try:
                    win.addstr(y, 0, labels.ellipsize(text, width - 1), style)
                except curses.error:
                    pass

        if self.saved:
            line(0, " Saved chats", curses.A_BOLD)
            size = max(1, height - 2)
            offset = max(0, self.choice - size + 1)
            for i, chat in enumerate(self.saved.chats[offset:offset + size], offset):
                line(i - offset + 1, f" {chat.kind.value:6} {chat.target}  {chat.cwd}",
                     curses.A_REVERSE if i == self.choice else 0)
            if not self.saved.chats:
                line(2, " No saved chats")
            line(height - 1, " j/k  Enter open  Esc back", curses.A_DIM)
            win.refresh()
            return
        subtitle = "Preview" if self.peek else "Sessions" if self.group else "Agents"
        if self.group and self.selected and not self.peek:
            sid = self.selected.alias.session
            subtitle = self.labels.session(sid) + " " + self.groups.get(sid, "")
        attention = "WAIT+DONE  " if self.attention else ""
        line(0, f" {attention}{subtitle}  {len(self.items)}  {self.query}".rstrip(), curses.A_BOLD)
        if self.help:
            for i, text in enumerate(("j/k ↑↓  move", "/  filter     Tab  group", "a  toggle WAIT + DONE",
                                      "v  preview    n  name",
                                      "Enter/click  jump", "Wheel  move", "Esc/q  cancel", "?  close help")):
                line(i + 2, " " + text)
        elif not self.items:
            line(2, " No matching WAIT or DONE" if self.attention else " No matching agents")
        elif self.peek:
            if self.selected:
                line(1, " " + self.selected.name, curses.A_REVERSE)
                for i, text in enumerate(self.frame.splitlines()[-max(1, height - 4):]):
                    line(2 + i, text)
            else:
                line(2, " Select another agent")
        else:
            size = max(0, height - 3)
            index = self.items.index(self.selected) if self.selected else 0
            offset = max(0, index - size + 1)
            positions = Counter(item.position for item in self.items)
            now = time.time()
            self.visible = self.items[offset:offset + size]
            for y, item in enumerate(self.visible, 1):
                style = self.colors.get(item.row.state.mark, 0)
                if item == self.selected:
                    style |= curses.A_REVERSE
                line(y, item.line(width - 1, now, positions[item.position] > 1), style)
            if self.selected and self.selected.detail:
                line(height - 2, " " + self.selected.detail, curses.A_BOLD)
        footer = " j/k  Enter  ?  Esc"
        if self.resumable and not self.peek:
            footer += "  r resume"
        if self.mode == "side":
            footer = f" {self.prefix} {self.side} close   ? help"
        if self.edit:
            footer = " Name: " + self.text if self.edit == "name" else " /" + self.query
        line(height - 1, footer, curses.A_DIM)
        win.refresh()

    def key(self, key: str | int | Mouse) -> bool:
        if self.mode == "side":
            if self.toggle:
                self.toggle = False
                if key == self.side:
                    return True
            if key == prefix_byte(self.prefix):
                self.toggle = True
                return False
        if isinstance(key, Mouse):
            if self.edit or not self.visible:
                return False
            if key.scroll:
                self.move(key.scroll)
                return False
            if not 1 <= key.row <= len(self.visible):
                return False
            self.selected = self.visible[key.row - 1]
            key = curses.KEY_ENTER
        enter = key in ("\n", "\r", curses.KEY_ENTER)
        if self.saved:
            if key in ("q", "\x1b"):
                self.saved = None
            elif enter and self.saved.chats:
                resume.open_chat(self.server, self.client, self.saved, self.choice)
                return True
            elif self.saved.chats and key in ("j", curses.KEY_DOWN, "k", curses.KEY_UP):
                delta = 1 if key in ("j", curses.KEY_DOWN) else -1
                self.choice = (self.choice + delta) % len(self.saved.chats)
            return False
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
            target = self.selected.key
            self.refresh()
            if not self.selected or self.selected.key != target:
                return False
            if not navigate.jump(self.server, self.client, self.selected.row, self.selected.alias,
                                 attention_only=self.attention):
                self.refresh()
                return False
            return self.mode != "session"
        elif key in ("j", curses.KEY_DOWN, "k", curses.KEY_UP):
            self.move(1 if key in ("j", curses.KEY_DOWN) else -1)
        elif key == "?":
            self.help = True
        elif not self.peek:
            if key == "r" and self.resumable and resume.mode(self.server) != "off":
                self.saved = resume.read(resume.path()).latest or resume.Snapshot("", (), {})
                self.choice = 0
            elif key == "a":
                self.attention = not self.attention
                self.next_read = 0
            elif key == "\t":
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

    def read_key(self, win: curses.window) -> str | int | Mouse | None:
        if time.monotonic() >= self.next_read:
            self.refresh()
        self.draw(win)
        win.timeout(max(1, int((self.next_read - time.monotonic()) * 1000)))
        try:
            key = win.get_wch()
            if key != getattr(curses, "KEY_MOUSE", None):
                return key
            _, _, row, _, button = curses.getmouse()
            if button == curses.BUTTON1_PRESSED:
                return Mouse(row)
            if button == curses.BUTTON4_PRESSED:
                return Mouse(row, -1)
            if WHEEL_DOWN and button == WHEEL_DOWN:
                return Mouse(row, 1)
            return None
        except curses.error:
            return None

    def loop(self, win: curses.window) -> None:
        setup_screen()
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
                server.publish("set -su " + token, schedule.dispatch(server))
