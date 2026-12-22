"""Keep the chat ID of each pane and write resume commands into tmux-resurrect saves."""

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from . import inventory, process, schedule
from .agents import AGENTS
from .codec import UUID
from .installation import setting
from .model import Event, Identity, Kind
from .tmux import Server, TmuxError

CHAT = "@am_chat"
HOOK = shlex.join([schedule.CLI, "save-chats"])
HOOK_OPTION = "@resurrect-hook-post-save-layout"


@dataclass(frozen=True)
class Chat:
    fingerprint: str
    revision: int
    uuid: str

    @classmethod
    def parse(cls, token: str) -> Chat | None:
        match = re.fullmatch(rf"([0-9a-f]+):([0-9]+):((?:{UUID.pattern})?)", token)
        return cls(match[1], int(match[2]), match[3]) if match else None

    def token(self) -> str:
        return f"{self.fingerprint}:{self.revision}:{self.uuid}"


@dataclass(frozen=True)
class LivePane:
    pane: str
    cwd: str
    command: str = ""


type Key = tuple[str, ...]


def enabled(server: Server) -> bool:
    return setting(server, "resurrect", "off") == "on"


def chat_update(server: Server, pane: str, owner: Identity, event: Event, session: str, revision: int) -> list[str]:
    if not enabled(server):
        return []
    known = Chat.parse(server.call("show", "-pqv", "-t", pane, CHAT))
    if known and revision <= known.revision:
        return []
    uuid = session if UUID.fullmatch(session) else ""
    if event == Event.END:
        other = known and known.fingerprint == owner.fingerprint and known.uuid.lower() != uuid.lower()
        uuid = known.uuid if known and uuid and other else ""
    return [f"set -pt {pane} {CHAT} {Chat(owner.fingerprint, revision, uuid).token()}"]


def resume_command(server: Server, kind: Kind) -> str:
    command = setting(server, f"resume-{kind}", kind)
    if not command.isprintable():
        raise TmuxError(f"invalid @agent-monitor-resume-{kind}")
    return f"{command} {AGENTS[kind].RESUME}"


def chat_id(owner: Identity, token: str) -> str:
    known = Chat.parse(token)
    if known and known.fingerprint == owner.fingerprint:
        return known.uuid
    launched = AGENTS[owner.kind].launched_chat(process.launch_flags(owner.pid))
    return launched if UUID.fullmatch(launched) else ""


def live_panes(server: Server) -> dict[Key, LivePane]:
    refs = {ref.pane: ref for ref in inventory.read(server)}
    for _ in range(3):
        processes = process.candidates_by_root(list(refs.values()))
        if all(processes.values()):
            break
    fields = ("pane_id", "session_name", "window_index", "pane_index", "pane_current_path", CHAT)
    result = {}
    for line in server.call("list-panes", "-a", "-F", "\t".join(f"#{{{name}}}" for name in fields)).splitlines():
        pane, *key, cwd, token = line.split("\t")
        owner = process.identify(refs[pane], processes[refs[pane].root]) if pane in refs else None
        command = ""
        if isinstance(owner, Identity) and not owner.stopped:
            command = f"{resume_command(server, owner.kind)} {chat_id(owner, token)}".rstrip()
        result[tuple(key)] = LivePane(pane, cwd, command)
    return result


def resumed_lines(lines: list[str], live: dict[Key, LivePane]) -> list[str]:
    rows = {i: line.split("\t") for i, line in enumerate(lines) if line.startswith("pane\t")}
    found = {i: live.get((row[1], row[2], row[5])) for i, row in rows.items()
             if len(row) == 11 and row[7].startswith(":/")}
    if any(not pane or pane.cwd != rows[i][7][1:].replace("\\ ", " ") for i, pane in found.items()):
        found = {}
    result = lines.copy()
    resumed = set()
    for i, row in rows.items():
        pane = found.get(i)
        if pane and pane.command and pane.pane not in resumed:
            resumed.add(pane.pane)
            row[-1] = ":" + pane.command
        elif os.path.basename(row[-1].removeprefix(":").partition(" ")[0]) in Kind:
            row[-1] = ":"
        result[i] = "\t".join(row)
    return result


def save_chats(server: Server, file: Path) -> None:
    try:
        live = live_panes(server)
    except OSError, TmuxError, ValueError:
        live = {}
    text = file.read_text("utf-8", "surrogateescape", newline="")
    partial = file.with_suffix(".partial")
    partial.write_text("\n".join(resumed_lines(text.split("\n"), live)), "utf-8", "surrogateescape", newline="")
    partial.replace(file)
