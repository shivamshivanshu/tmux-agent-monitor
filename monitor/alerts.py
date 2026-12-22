"""Server-scoped ownership and at-most-once terminal alerts."""

import re
import time
from contextlib import nullcontext, suppress
from dataclasses import replace
from typing import NamedTuple

from . import codec, navigate, process, report, wezterm
from .model import (
    AlertAction,
    Identity,
    PaneRef,
    Phase,
    Row,
    Unknown,
    WaitReason,
)
from .notify import ALERT_OWNER
from .tmux import Server, TmuxError

WATCH = "@am_alerts"
BASELINE = "baseline"
MAX_BYTES = 32000
EXPIRY_MS = 30000
GRACE_MS = 1000
ACTIONABLE = (WaitReason.PERMISSION, WaitReason.APPROVAL, WaitReason.QUESTION)


class AlertState(NamedTuple):
    notice: str
    reason: str = "-"
    started_ms: int = 0

    def due(self, now: int) -> bool:
        return self.started_ms > 0 and now - self.started_ms >= GRACE_MS


type Watch = dict[str, AlertState]
BLOCKED = AlertState("-")


def handoff(server: Server, feed: wezterm.Feed, target: wezterm.Attachment) -> None:
    selected = replace(target, alerts=True)
    staged = replace(feed, clients=tuple(selected if a == target else a for a in feed.clients))
    owner_uncertain = False
    try:
        wezterm.save(server, staged)
        saved, live = wezterm.subscriptions(server)
        if saved != staged or selected not in live:
            raise TmuxError("alert destination change failed")
        owner_uncertain = True
        server.publish(f"set -s {WATCH} {BASELINE}", f"set -s {ALERT_OWNER} monitor")
        owner = server.call("show", "-sqv", ALERT_OWNER)
        owner_uncertain = False
        if owner != "monitor":
            raise TmuxError("hook handoff failed")
    except (OSError, TmuxError) as error:
        # A lost publication reply can leave the monitor as the only sender.
        with suppress(OSError, TmuxError):
            if not owner_uncertain or server.call("show", "-sqv", ALERT_OWNER) != "monitor":
                if wezterm.load(server) == staged:
                    wezterm.save(server, feed)
        if isinstance(error, TmuxError):
            raise
        raise TmuxError("hook handoff failed") from error


def configure(server: Server, action: AlertAction, name: str | None, confirmed: bool) -> str:
    if action not in AlertAction:
        raise TmuxError("invalid alert action")
    enable = action == AlertAction.ON
    if enable and not (server.epoch and confirmed):
        raise TmuxError("install the monitor and use --confirm-hooks after checking hook ownership")
    if not enable and (name or confirmed):
        raise TmuxError("--client and --confirm-hooks apply only to alerts on")
    client = navigate.resolve(server, name) if enable else None
    with server.writer(), server.alert_lock():
        feed, clients = wezterm.subscriptions(server)
        if client:
            navigate.verify_client(server, client)
            prefix = wezterm.client_prefix(client)
            target = next((a for a in clients if a.client.startswith(prefix)), None)
            if not target or server.call("display", "-p", wezterm.ENABLED) != "1":
                raise TmuxError("enable wezterm summary or detail on that client first")
            if any(a.alerts for a in clients):
                raise TmuxError("run alerts off before selecting a destination")
            handoff(server, replace(feed, clients=clients), target)
            return action
        updated = replace(feed, clients=tuple(replace(a, alerts=False) for a in clients))
        if updated != feed:
            wezterm.save(server, updated)
            if wezterm.load(server) != updated:
                raise TmuxError("alert destination change failed")
        server.publish(f"set -su {WATCH}")
        if action == AlertAction.RESTORE_HOOKS:
            server.publish(f"set -su {ALERT_OWNER}")
            if server.call("show", "-sqv", ALERT_OWNER):
                raise TmuxError("hook restoration failed")
        return action


def watch_token(server_id: str, now: int, watch: Watch) -> str:
    entries = (f"{key},{item.notice},{item.reason},{item.started_ms}" for key, item in watch.items())
    return " ".join([server_id, str(now), *entries])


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
        result[key] = AlertState(notice, reason, int(started))
    return result


def advance(prior: Watch | None, rows: list[Row], server_id: str, now: int) -> tuple[Watch, list[Row]]:
    watch: Watch = {}
    due = []
    for row in rows:
        state = row.state
        key = wezterm.digest(row.key)
        if state.phase in (Phase.UNKNOWN, Phase.SUSPENDED):
            watch[key] = BLOCKED
            continue
        if state.phase != Phase.WAITING:
            continue
        notice = wezterm.notice_id(server_id, row)
        old = prior.get(key) if prior is not None else AlertState(notice)
        if old and (old.notice == "-" or (old.notice == notice and old.reason == "-")):
            watch[key] = AlertState(notice)
        elif state.source != "hook" or state.rule not in ACTIONABLE:
            watch[key] = AlertState(notice, "pending")
        elif not old or old.notice != notice or not old.started_ms:
            watch[key] = AlertState(notice, state.rule, now)
        elif row.ref.inbox or not old.due(now):
            watch[key] = old
        else:
            watch[key] = AlertState(notice)
            due.append(row)
    return watch, due


def pending_baseline(prior: Watch | None, refs: list[PaneRef]) -> Watch:
    blocked: Watch = {}
    for ref in refs:
        if not ref.inbox or ref.dead:
            continue
        hint = report.pending(ref.inbox, Unknown("unverified"), codec.decode(ref.record))
        if hint and hint.event.requests_attention:
            key = wezterm.digest((ref.pane, hint.fingerprint))
            if prior is None or hint.acknowledged or prior.get(key) == BLOCKED:
                blocked[key] = BLOCKED
    return blocked


def confirm(server: Server, due: list[Row]) -> list[Row]:
    rows = wezterm.snapshot(server)
    if not rows:
        return []
    fresh = {r.ref.pane: r.ref for r in rows}
    owners = process.candidates_by_root([r.ref for r in due])
    confirmed = []
    for row in due:
        server.timeout()
        ref = fresh.get(row.ref.pane)
        if not ref or ref.inbox or ref.record != row.ref.record or ref.root != row.ref.root:
            continue
        owner = process.identify(ref, owners[ref.root])
        if (isinstance(owner, Identity) and not owner.stopped
                and (owner.kind, owner.fingerprint) == (row.state.kind, row.state.fingerprint)):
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
    server = server.within(wezterm.BUDGET)
    can_send = False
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
        can_send = prior is not None and any(item.due(now) for item in prior.values())
        with server.writer(inbox=True) if can_send else nullcontext():
            settled, refs = wezterm.scan_panes(server)
            rows = wezterm.committed_rows(refs)
            if settled and rows is not None:
                watch, due = advance(prior, rows, feed.server_id, now)
                watch.update(pending_baseline(prior, refs))
            elif prior is None:
                if full:
                    server.publish(f"set -s {WATCH} continuing")
                return False
            else:
                # A follow-up can consume the blocked inbox before the next settled scan.
                watch = prior | pending_baseline(prior, refs)
                for row in rows or ():
                    if row.state.phase in (Phase.UNKNOWN, Phase.SUSPENDED):
                        watch[wezterm.digest(row.key)] = BLOCKED
                if watch == prior:
                    return False
                now = int(saved.split()[1])
                due = []
            token = watch_token(feed.server_id, now, watch)
            if len(token) > MAX_BYTES:
                server.publish(f"set -s {WATCH} {BASELINE}")
                return False
            # Running out of time before the alert is recorded as sent leaves it due for the next poll.
            confirmed = confirm(server, due) if due else []
            server.publish(f"set -s {WATCH} '{token}'")
            # A recorded alert is never retried, so slow checks must not use up its delivery time.
            server = server.within(wezterm.BUDGET)
            if (confirmed and server.call("show", "-sqv", WATCH) == token
                    and server.call("show", "-sqv", ALERT_OWNER) == "monitor"):
                wezterm.deliver(server, feed, target, toast(confirmed))
        return any(item.started_ms for item in watch.values())
    except OSError, TmuxError, ValueError:
        return can_send
