import os
import time
from dataclasses import dataclass, replace

from . import codec, inventory, process, reduce, report
from .model import Absent, Event, Identity, PaneRef, PaneState, Unknown
from .tmux import Server, TmuxError

BUDGET = 0.75


@dataclass
class ScanStats:
    candidates: int = 0
    stale: int = 0
    deferred: int = 0


def visible(server: Server, refs: list[PaneRef], clients: list[inventory.Client]) -> set[str]:
    if not clients:
        return set()
    modes = {ref.pane for ref in refs if ref.mode}
    fmt = " ".join("#{@am_picker_" + client.key + "}" for client in clients)
    flags = server.call("display", "-p", "#{focus-events} " + fmt).split(" ")
    focus = flags[0] == "1"
    viewed = set()
    for client, pid in zip(clients, flags[1:]):
        if client.pane in modes or (focus and not client.focused):
            continue
        if pid.isdigit():
            try:
                os.kill(int(pid), 0)
                continue
            except ProcessLookupError:
                pass
        viewed.add(client.pane)
    return viewed


def updates(ref: PaneRef, prior: PaneState | None, state: PaneState | None,
            owner: Identity | Unknown | Absent, inbox: str) -> list[str]:
    ignored = isinstance(owner, Absent)
    if state is None:
        token = ""
    else:
        token = ref.record if state is prior else codec.encode(state)
    mark = state.mark if state else ""
    changes = []
    for name, before, after in (("record", ref.record, token), ("mark", ref.mark, mark),
                                ("inbox", ref.inbox, inbox),
                                ("ignore", "1" if ref.ignored else "", "1" if ignored else "")):
        if before != after:
            if after:
                changes.append(f"set -p -t {ref.pane} @am_{name} {after}")
            else:
                changes.append(f"set -pu -t {ref.pane} @am_{name}")
    if ref.label and not isinstance(owner, Unknown) and (not state or not ref.label.startswith(state.label_prefix)):
        changes.append(f"set -pu -t {ref.pane} @am_label")
    return changes


def reconcile(server: Server, trigger: str, budget: float = BUDGET, *, temporary: set[str] | None = None) -> ScanStats:
    start = time.monotonic()
    wall = time.time()
    stats = ScanStats()
    refs, meta, clients = inventory.scan_inputs(server)
    if temporary:
        clients = [c for c in clients if f"{c.key}:{c.target}" not in temporary]
    prior_clean: str | None
    cursor, prior_clean = meta.split(":")
    clean = not cursor or prior_clean == "1"
    prior = {ref.pane: codec.decode(ref.record) for ref in refs}
    if cursor:
        remaining = set(cursor.split(","))
        refs = [r for r in refs if r.inbox or r.pane in remaining]
    refs.sort(key=lambda r: not r.inbox)
    full_scan = trigger in ("manual", "periodic", "bootstrap")
    owners = process.candidates_by_root(refs)
    viewed: set[str] | None = None
    changes = []
    next_cursor = ""
    scanned = False
    for index, ref in enumerate(refs):
        owner = process.identify(ref, owners[ref.root])
        blocked = isinstance(owner, Unknown) or isinstance(owner, Identity) and owner.stopped
        # A retained inbox cannot take the first slot on every continuation.
        if cursor and ref.pane not in remaining and blocked:
            continue
        if scanned and time.monotonic() - start >= budget:
            next_cursor = ",".join(r.pane for r in refs[index:])
            stats.deferred = len(refs) - index
            break
        scanned = True
        if isinstance(owner, Identity) and not owner.stopped:
            stats.candidates += 1
        previous = prior[ref.pane]
        hint = (report.pending(ref.inbox, server.epoch, owner, previous)
                if ref.inbox and not isinstance(owner, Absent) else None)
        new_stop = hint and hint.event == Event.STOP and not hint.acknowledged
        if viewed is None and ((previous and previous.unread) or new_stop):
            viewed = visible(server, refs, clients)
        focused = viewed is not None and ref.pane in viewed
        state = reduce.step(previous, owner, focused, wall, hint)
        inbox = ""
        if blocked and hint:
            inbox = ref.inbox
            if not hint.acknowledged and (hint.event.requests_attention or (focused and hint.event == Event.STOP)):
                inbox = codec.encode_hint(replace(hint, acknowledged=True))
        commands = updates(ref, previous, state, owner, inbox)
        if commands:
            changes.append((ref, owner, commands, inbox))

    if changes:
        # Submissions share only this final compare-and-consume section.
        with server.writer(inbox=True):
            fresh = {r.pane: r for r in inventory.read(server, verify=True)}
            snapshot = process.candidates_by_root([fresh[r.pane] for r, *_ in changes if r.pane in fresh])
            batch = []
            cleared = set()
            for ref, owner, commands, inbox in changes:
                current = fresh.get(ref.pane)
                if (not current or current.root != ref.root or current.inbox != ref.inbox
                        or process.identify(current, snapshot[current.root]) != owner):
                    stats.stale += 1
                    continue
                if ref.inbox and not inbox:
                    cleared.add(ref.pane)
                batch.extend([*server.pane_write(ref, commands), ";"])
            # Invalidate the prior snapshot before the first pane mutation, even if interrupted.
            if prior_clean == "1":
                batch[:0] = ["if-shell", "-F", server.guard, "set -s @am_scan_clean 0", ";"]
                prior_clean = "0"
            # if-shell can succeed without running its guarded writes.
            status = ("list-panes", "-a", "-F", "#{?#{@am_inbox},#{pane_id},}")
            commit: tuple[str, ...] = ()
            if clean and not stats.stale and not full_scan and cursor == next_cursor:
                commit = (";", "if-shell", "-F", server.guard, "set -s @am_scan_clean 1")
                prior_clean = "1"
            try:
                published = server.call(*batch, *status, *commit)
            except TmuxError:
                prior_clean = None
                stats.stale += 1
                published = server.call(*status)
        stats.stale += len(cleared.intersection(published.splitlines()))

    metadata = []
    if cursor != next_cursor:
        metadata.append(f"set -s @am_cursor '{next_cursor}'" if next_cursor else "set -su @am_cursor")
    if full_scan:
        metadata.append(f"set -s @am_last_scan {int(time.time())}")
    settled = str(int(clean and not stats.stale))
    if prior_clean != settled:
        metadata.append(f"set -s @am_scan_clean {settled}")
    server.publish(*metadata)
    return stats
