from __future__ import annotations

import re
from dataclasses import dataclass, replace

from . import codec
from .model import Alias, PaneRef, Row
from .tmux import Server, TmuxError

FIELDS = ("session_id", "window_id", "window_index", "pane_id", "pane_index", "pane_tty",
          "pane_pid", "pane_width", "pane_height", "pane_dead", "pane_output_generation",
          "@am_record", "@am_mark", "@am_label", "pane_in_mode", "@am_ignore", "@am_inbox")


def field(name: str) -> str:
    value = "#{" + name + "}"
    if name.startswith("@"):
        checked = "#{?#{m/r:^[a-zA-Z0-9_=-]*$," + value + "}," + value + ",!}"
        return "#{?#{==:" + value + ",},," + checked + "}"
    return value


FORMAT = "\t".join(map(field, FIELDS))
VERIFY_FORMAT = "\t".join(field(name) if not name.startswith("@") or name == "@am_inbox" else ""
                          for name in FIELDS)
CLIENTS = ("list-clients", "-F", "#{client_name} #{client_pid} #{client_created} #{session_id} #{window_id} "
           "#{pane_id} #{client_control_mode} #{client_flags}")


def parse_pane(line: str) -> PaneRef | None:
    parts = line.split("\t")
    if len(parts) != len(FIELDS):
        return None
    sid, wid, index, pane, number, tty, pid, w, h, dead, gen, raw, mark, label, mode, ignore, inbox = parts
    if not re.fullmatch(r"\$\d+@\d+%\d+", sid + wid + pane):
        return None
    if not all(v.isdigit() for v in (index, number, pid, w, h, dead, mode)):
        return None
    alias = Alias(sid, wid, int(index))
    return PaneRef(pane, (alias,), int(number), tty, int(pid), int(w), int(h),
                   dead == "1", int(gen) if gen.isdigit() else None, raw, mark, label,
                   mode == "1", ignore == "1", inbox if len(inbox) <= codec.MAX_TOKEN else "!")


def read_pane(server: Server, pane: str) -> PaneRef | None:
    ref = parse_pane(server.call("display-message", "-p", "-t", pane, FORMAT))
    return ref if ref and ref.pane == pane else None


def read(server: Server, *, verify: bool = False) -> list[PaneRef]:
    return parse_panes(server.call("list-panes", "-a", "-F", VERIFY_FORMAT if verify else FORMAT))


def parse_panes(output: str, *, strict: bool = False) -> list[PaneRef]:
    panes: dict[str, PaneRef] = {}
    for line in output.splitlines():
        ref = parse_pane(line)
        if not ref:
            if strict:
                raise TmuxError("invalid pane inventory")
            continue
        prior = panes.get(ref.pane)
        if prior:
            if strict and (prior.dead, prior.record, prior.mark) != (ref.dead, ref.record, ref.mark):
                raise TmuxError("inconsistent linked pane")
            aliases = prior.aliases + ref.aliases
            ref = replace(prior, aliases=tuple(sorted(aliases, key=lambda a: int(a.session[1:]))))
        panes[ref.pane] = ref
    return list(panes.values())


def rows(server: Server) -> list[Row]:
    return [Row(ref, state) for ref in read(server) if not ref.dead and (state := codec.decode(ref.record))]


@dataclass(frozen=True)
class Client:
    name: str
    pid: int
    created: int
    session: str
    window: str
    pane: str
    focused: bool

    @property
    def key(self) -> str:
        return f"{self.pid}_{self.created}"

    @property
    def target(self) -> str:
        return f"{self.session}:{self.window}.{self.pane}"


def clients(server: Server) -> list[Client]:
    return parse_clients(server.call(*CLIENTS))


def parse_clients(output: str) -> list[Client]:
    result = []
    for line in output.splitlines():
        parts = line.split(" ", 7)
        if len(parts) != 8:
            continue
        name, pid, created, sid, wid, pane, control, flags = parts
        if control == "1" or not re.fullmatch(r"/dev/[A-Za-z0-9_./-]+", name):
            continue
        if not pid.isdigit() or not created.isdigit():
            continue
        result.append(Client(name, int(pid), int(created), sid, wid, pane,
                             "focused" in flags.split(",")))
    return result


def scan_inputs(server: Server) -> tuple[list[PaneRef], str, list[Client]]:
    output = server.call("list-panes", "-a", "-F", FORMAT, ";", "display", "-p", "clients", ";",
                         *CLIENTS, ";", "display", "-p", "scan #{@am_cursor}:#{@am_W}:#{@am_R}:#{@am_D}:"
                         "#{==:#{@am_scan_clean},1}")
    panes, rest = output.split("\nclients", 1)
    viewers, meta = rest.split("\nscan ", 1)
    return parse_panes(panes), meta, parse_clients(viewers)
