from __future__ import annotations

import argparse
import os

from . import codec, inventory, process, schedule
from .inventory import Client
from .model import Alias, Identity, PaneRef, Phase, Row
from .tmux import Server, TmuxError, inherited


def priority(row: Row) -> tuple[int, float, int]:
    state = row.state
    rank = {"W": 0, "D": 1, "R": 2}.get(state.mark, {
        Phase.UNKNOWN: 3, Phase.IDLE: 4, Phase.SUSPENDED: 5,
    }.get(state.phase, 3))
    return rank, state.since if rank < 2 else 0, int(row.ref.pane[1:])


def preferred(ref: PaneRef, client: Client) -> Alias:
    return next((a for a in ref.aliases if a.session == client.session), ref.aliases[0])


def choose(rows: list[Row], client: Client, action: str) -> Row | None:
    def location(row: Row) -> tuple[int, int, int]:
        alias = preferred(row.ref, client)
        return int(alias.session[1:]), int(alias.window[1:]), int(row.ref.pane[1:])

    if action == "attention":
        order = sorted((r for r in rows if r.state.mark in ("W", "D")), key=priority)
    else:
        order = sorted((r for r in rows if r.state.phase != Phase.SUSPENDED),
                       key=location, reverse=action == "previous")
    if not order:
        return None
    for i, row in enumerate(order):
        if row.ref.pane == client.pane:
            return order[(i + 1) % len(order)]
    return order[0]


def resolve(server: Server, name: str | None, source: str | None = None) -> Client:
    clients = inventory.clients(server)
    if name:
        matches = [c for c in clients if c.name == name]
    elif inherited() == (server.socket, server.pid):
        matches = [c for c in clients if c.pane == os.environ.get("TMUX_PANE")]
    else:
        matches = []
    if len(matches) != 1:
        raise TmuxError("specify one interactive --client")
    client = matches[0]
    if source and source != f"{client.key}:{client.session}:{client.window}:{client.pane}":
        raise TmuxError("client moved or reattached")
    return client


def verify_client(server: Server, client: Client) -> None:
    live = resolve(server, client.name)
    if live.key != client.key or live.target != client.target or not server.current():
        raise TmuxError("client or installation changed")


def live_ref(server: Server, row: Row) -> PaneRef:
    ref = next((r for r in inventory.read(server) if r.pane == row.ref.pane), None)
    if ref:
        owner = process.identify(ref, process.snapshot([ref]))
        if isinstance(owner, Identity) and not owner.stopped and owner.fingerprint == row.state.fingerprint:
            return ref
    raise TmuxError("agent no longer available")


def message(server: Server, client: Client, text: str) -> None:
    server.call("display-message", "-c", client.name, text)


def switch(server: Server, client: Client, target: str) -> None:
    verify_client(server, client)
    server.call("switch-client", "-Z", "-c", client.name, "-t", target)
    live = resolve(server, client.name)
    if live.key != client.key or live.target != target:
        raise TmuxError("target changed")


def origin(server: Server, client: Client) -> str | None:
    from .sidebar import option, work_pane

    fmt = "#{?@am_origin_" + client.key + ",1,0} #{" + option(client.session) + "}"
    saved, value = server.call("display", "-pt", client.pane, fmt).split(" ", 1)
    if saved == "1":
        return None
    pane = work_pane(server, client, value)
    target = f"{client.session}:{client.window}.{pane}"
    ref = inventory.read_pane(server, pane) if pane else None
    if ref and not ref.dead and ref.aliases[0].window == client.window:
        root = process.snapshot([ref]).get(ref.root)
        if root:
            return f"{server.epoch},{client.key},{target},{process.root_key(root)}"
    if pane != client.pane:
        return None
    raise TmuxError("origin process unavailable")


def jump(server: Server, client: Client, row: Row, alias: Alias | None = None, *,
         attention_only: bool = False) -> bool:
    with server.writer():
        value = origin(server, client)
        ref = live_ref(server, row)
        if attention_only:
            current = codec.decode(ref.record)
            if not current or current.fingerprint != row.state.fingerprint or current.mark not in ("W", "D"):
                return False
        choice = alias or preferred(ref, client)
        if not any(a.window == choice.window and a.session == choice.session for a in ref.aliases):
            raise TmuxError("agent moved")
        target = choice.target(ref.pane)
        if target == client.target:
            message(server, client, "Agent already selected")
            return True
        switch(server, client, target)
        if value:
            server.publish(f"set -s @am_origin_{client.key} '{value}'")
    server.call("run-shell", "-b", schedule.callback(server, "scan event"))
    return True


def back(server: Server, client: Client) -> None:
    with server.writer():
        verify_client(server, client)
        name = "@am_origin_" + client.key
        value = server.call("show", "-sqv", name)
        if not value:
            message(server, client, "No saved origin")
            return
        fields = value.split(",")
        if len(fields) == 4 and fields[:2] == [server.epoch, client.key]:
            for ref in inventory.read(server):
                targets = [a.target(ref.pane) for a in ref.aliases]
                if ref.dead or fields[2] not in targets:
                    continue
                root = process.snapshot([ref]).get(ref.root)
                if root and process.root_key(root) == fields[3]:
                    switch(server, client, fields[2])
                    server.publish(f"set -su {name}")
                    return
        server.publish(f"set -su {name}")
        message(server, client, "Saved origin closed, moved or replaced")


def interactive(server: Server, args: argparse.Namespace) -> None:
    client = resolve(server, args.client, args.source)
    if args.command == "back":
        back(server, client)
    elif args.command == "jump":
        row = choose(inventory.rows(server), client, args.action)
        if row:
            jump(server, client, row)
        else:
            message(server, client, "No matching agents")
    else:
        from .picker import run
        run(server, client, getattr(args, "mode", args.command))
