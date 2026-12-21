from __future__ import annotations

import curses
from dataclasses import dataclass
from typing import Callable

from . import resume
from .inventory import Client
from .tmux import Server


@dataclass
class SavedChats:
    snapshot: resume.Snapshot | None
    choice: int = 0

    def draw(self, height: int, line: Callable[[int, str, int], None]) -> None:
        line(0, " Saved chats", curses.A_BOLD)
        chats = self.snapshot.chats if self.snapshot else ()
        size = max(1, height - 2)
        offset = max(0, self.choice - size + 1)
        for i, chat in enumerate(chats[offset:offset + size], offset):
            line(i - offset + 1, f" {chat.kind.value:6} {chat.target}  {chat.cwd}",
                 curses.A_REVERSE if i == self.choice else 0)
        if not chats:
            line(2, " No saved chats", 0)
        line(height - 1, " j/k  Enter open  Esc back", curses.A_DIM)

    def key(self, key: str | int, server: Server, client: Client) -> bool:
        if not self.snapshot or not self.snapshot.chats:
            return False
        if key in ("\n", "\r", curses.KEY_ENTER):
            resume.open_chat(server, client, self.snapshot, self.choice)
            return True
        if key in ("j", curses.KEY_DOWN, "k", curses.KEY_UP):
            delta = 1 if key in ("j", curses.KEY_DOWN) else -1
            self.choice = (self.choice + delta) % len(self.snapshot.chats)
        return False
