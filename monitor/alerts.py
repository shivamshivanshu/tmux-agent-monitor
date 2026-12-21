"""Server-scoped ownership and at-most-once terminal alerts."""

import re
import time
from dataclasses import replace

from . import navigate, process, reduce, scan, wezterm
from .model import Evidence, Identity, Phase, Row, WaitReason
from .notify import ALERT_OWNER
from .tmux import Server, TmuxError

WATCH = "@am_alerts"
BASELINE = "baseline"
MAX_BYTES = 32000
EXPIRY_MS = 30000
ACTIONABLE = (WaitReason.PERMISSION, WaitReason.APPROVAL, WaitReason.QUESTION)
type Watch = dict[str, tuple[str, str, int]]
BLOCKED = ("-", "-", 0)


def configure(server: Server, action: str, name: str | None, confirmed: bool) -> str:
    enable = action == "on"
    if enable and not (server.epoch and confirmed):
        raise TmuxError("install the monitor and use --confirm-hooks after checking hook ownership")
    if not enable and (name or confirmed):
        raise TmuxError("--client and --confirm-hooks apply only to alerts on")
    client = navigate.resolve(server, name) if enable else None
    with server.writer():
        feed, clients = wezterm.subscriptions(server)
        target = None
        if client:
            navigate.verify_client(server, client)
            prefix = wezterm.client_prefix(client)
            target = next((a for a in clients if a.client.startswith(prefix)), None)
            if not target or server.call("display", "-p", wezterm.ENABLED) != "1":
                raise TmuxError("enable wezterm summary or detail on that client first")
            if any(a.alerts for a in clients):
                raise TmuxError("run alerts off before selecting a destination")
            server.publish(f"set -s {ALERT_OWNER} monitor", f"set -s {WATCH} {BASELINE}")
            if server.call("show", "-sqv", ALERT_OWNER) != "monitor":
                raise TmuxError("hook handoff failed")
        updated = replace(feed, clients=tuple(replace(a, alerts=a == target) for a in clients))
        if updated != feed:
            wezterm.save(server, updated)
            if wezterm.load(server) != updated:
                raise TmuxError("alert destination change failed")
        if not enable:
            server.publish(f"set -su {WATCH}")
            if action == "restore-hooks":
                server.publish(f"set -su {ALERT_OWNER}")
                if server.call("show", "-sqv", ALERT_OWNER):
                    raise TmuxError("hook restoration failed")
        return action


def previous(token: str, server_id: str, now: int) -> Watch | None:
    if len(token) > MAX_BYTES or not re.fullmatch(
            r"[a-f0-9]{24} [0-9]{1,16}(?: [a-f0-9]{24},(?:[a-f0-9]{24}|-),"
            r"(?:approval|permission|question|pending|-),[0-9]{1,16})*", token):
        return None
    generation, last, *entries = token.split()
    if generation != server_id or not 0 <= now - int(last) < EXPIRY_MS:
        return None
    result = {}
    for entry in entries:
        key, notice, reason, started = entry.split(",")
        if key in result or int(started) > int(last):
            return None
        result[key] = notice, reason, int(started)
    return result


def advance(prior: Watch | None, rows: list[Row], server_id: str, now: int) -> tuple[Watch, list[Row]]:
    watch: Watch = {}
    due = []
    for row in rows:
        state = row.state
        key = wezterm.digest(row.key)
        if state.uncertain is not None or state.phase in (Phase.UNKNOWN, Phase.SUSPENDED):
            watch[key] = BLOCKED
            continue
        if state.phase != Phase.WAITING:
            continue
        notice = wezterm.notice_id(server_id, row)
        old, reason, started = prior.get(key, ("", "", 0)) if prior is not None else (notice, "-", 0)
        if old == "-" or (old == notice and reason == "-"):
            watch[key] = old, "-", 0
        elif state.needs_followup or row.ref.inbox or state.source != "screen" or state.rule not in ACTIONABLE:
            watch[key] = notice, "pending", 0
        elif old != notice or reason != state.rule or not started:
            watch[key] = notice, state.rule, now
        elif now - started < reduce.REDRAW_SECONDS * 1000:
            watch[key] = old, reason, started
        else:
            watch[key] = notice, "-", 0
            due.append(row)
    return watch, due


def confirm(server: Server, due: list[Row]) -> list[Row]:
    rows = wezterm.snapshot(server)
    if not rows:
        return []
    fresh = {r.ref.pane: r.ref for r in rows}
    owners = process.candidates_by_root([r.ref for r in due])
    confirmed = []
    for row in due:
        ref = fresh.get(row.ref.pane)
        if not ref or ref.inbox or ref.record != row.ref.record or ref.root != row.ref.root:
            continue
        owner = process.identify(ref, owners[ref.root])
        if (isinstance(owner, Identity) and owner.fingerprint == row.state.fingerprint
                and scan.observe(server, ref, owner) == Evidence(Phase.WAITING, row.state.rule)):
            confirmed.append(row)
    return confirmed


def toast(rows: list[Row]) -> bytes:
    if len(rows) == 1:
        state = rows[0].state
        action = "input" if state.rule == WaitReason.QUESTION else "approval"
        text = f"{state.kind.title()} needs {action}"
    else:
        text = f"{len(rows)} agents need input or approval"
    return f"\x1b]9;{text}\x07".encode()


def poll(server: Server, *, full: bool) -> bool:
    """Run after publication under the writer. Return whether to schedule a follow-up."""
    server = replace(server, deadline=time.monotonic() + wezterm.BUDGET)
    try:
        feed = wezterm.load(server)
        target = next((a for a in feed.clients if a.alerts), None)
        if not target:
            server.publish(f"set -su {WATCH}")
            return False
        now = int(time.time() * 1000)
        saved = server.call("show", "-sqv", WATCH)
        prior = previous(saved, feed.server_id, now)
        if prior is None and saved != "continuing":
            if saved != BASELINE:
                server.publish(f"set -s {WATCH} {BASELINE}")
            if not full:
                return False
        rows = wezterm.snapshot(server)
        if rows is None:
            if full and prior is None:
                server.publish(f"set -s {WATCH} continuing")
            return False
        watch, due = advance(prior, rows, feed.server_id, now)
        token = " ".join([feed.server_id, str(now), *(f"{k},{n},{r},{s}" for k, (n, r, s) in watch.items())])
        if len(token) > MAX_BYTES:
            server.publish(f"set -s {WATCH} {BASELINE}")
            return False
        server.publish(f"set -s {WATCH} '{token}'")
        if due and server.call("show", "-sqv", WATCH) == token:
            with server.writer(inbox=True):
                confirmed = confirm(server, due)
                if confirmed and server.call("show", "-sqv", ALERT_OWNER) == "monitor":
                    wezterm.deliver(server, feed, target, toast(confirmed))
        return any(started for _, _, started in watch.values())
    except OSError, TmuxError, ValueError:
        return False
