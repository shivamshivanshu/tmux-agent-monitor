from __future__ import annotations

import os
import time
from dataclasses import dataclass, replace

from . import codec, inventory, process, reduce, report, rules
from .model import Absent, Evidence, Identity, PaneRef, PaneState, Phase, Unknown
from .tmux import Server, TmuxError

BUDGET = 0.75


@dataclass(frozen=True)
class Observation:
    epoch: str
    pane: str
    root: int
    owner: Identity
    width: int
    height: int
    record: str


GenerationCache = dict[Observation, int]


@dataclass
class ScanStats:
    candidates: int = 0
    captures: int = 0
    stale: int = 0
    failures: int = 0
    deferred: int = 0
    pending: bool = False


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


def observe(server: Server, ref: PaneRef, identity: Identity | Unknown | Absent) -> Evidence:
    if not isinstance(identity, Identity):
        return Evidence(Phase.UNKNOWN, "unavailable", "process")
    if identity.stopped:
        return reduce.STOPPED
    return rules.classify(identity, server.viewport(ref))


def sample(server: Server, ref: PaneRef, owner: Identity | Unknown | Absent, prior: PaneState | None,
           viewed: bool, full: bool, stats: ScanStats, wall: float,
           previous: GenerationCache | None, confirmed: GenerationCache) -> PaneState | None:
    key = None
    if isinstance(owner, Identity) and not owner.stopped:
        stats.candidates += 1
        if (not full and not ref.inbox and prior and owner.fingerprint == prior.fingerprint
                and prior.phase not in (Phase.SUSPENDED, Phase.UNKNOWN)
                and ref.generation is not None
                and (prior.width, prior.height) == (ref.width, ref.height)
                and not prior.needs_followup):
            if prior.generation == ref.generation:
                return replace(prior, unread=False) if prior.unread and viewed else prior
            if previous is not None and prior.generation is not None:
                key = Observation(server.epoch, ref.pane, ref.root, owner, ref.width, ref.height, ref.record)
                if previous.get(key) == ref.generation:
                    if prior.unread and viewed:
                        return replace(prior, generation=ref.generation, unread=False)
                    confirmed[key] = ref.generation
                    return prior
        stats.captures += 1
    try:
        evidence = observe(server, ref, owner)
    except TmuxError:
        stats.failures += 1
        evidence = Evidence(Phase.UNKNOWN, "capture-unavailable")
    now = time.monotonic()
    hint = (report.pending(ref.inbox, server.epoch, owner, prior, now)
            if ref.inbox and isinstance(owner, Identity) else None)
    state = reduce.step(prior, owner, evidence, now, viewed, wall, hint)
    if not state:
        return None
    if key and prior and ref.generation is not None and codec.encode(state) == ref.record:
        confirmed[key] = ref.generation
        return prior
    return replace(state, generation=ref.generation, width=ref.width, height=ref.height)


def updates(ref: PaneRef, prior: PaneState | None, state: PaneState | None, ignored: bool) -> list[str]:
    if state is None:
        token = ""
    else:
        token = ref.record if state is prior else codec.encode(state)
    mark = state.mark if state else ""
    changes = []
    for name, before, after in (("record", ref.record, token), ("mark", ref.mark, mark),
                                ("ignore", "1" if ref.ignored else "", "1" if ignored else "")):
        if before != after:
            if after:
                changes.append(f"set -p -t {ref.pane} @am_{name} {after}")
            else:
                changes.append(f"set -pu -t {ref.pane} @am_{name}")
    if ref.inbox:
        changes.append(f"set -pu -t {ref.pane} @am_inbox")
    if ref.label and (not state or not ref.label.startswith(state.label_prefix)):
        changes.append(f"set -pu -t {ref.pane} @am_label")
    return changes


def counts(marks: dict[str, str]) -> list[str]:
    return [str(sum(m == mark for m in marks.values())) for mark in "WRD"]


def reconcile(server: Server, trigger: str, budget: float = BUDGET, *, temporary: set[str] | None = None,
              cache: GenerationCache | None = None) -> ScanStats:
    # Retain only observations confirmed by this pass under the epoch's writer lock.
    previous = cache.copy() if cache is not None and trigger == "event" else None
    if cache is not None:
        cache.clear()
    confirmed: GenerationCache = {}
    start = time.monotonic()
    wall = time.time()
    stats = ScanStats()
    refs, meta, clients = inventory.scan_inputs(server)
    if temporary:
        clients = [c for c in clients if f"{c.key}:{c.target}" not in temporary]
    marks = {ref.pane: ref.mark for ref in refs}
    cursor, *totals, prior_clean = meta.split(":")
    clean = not cursor or prior_clean == "1"
    prior = {ref.pane: codec.decode(ref.record) for ref in refs}
    if cursor:
        remaining = set(cursor.split(","))
        refs = [r for r in refs if r.inbox or r.pane in remaining]
        stats.pending = any(state and state.needs_followup
                            for pane, state in prior.items() if pane not in remaining)
    else:
        refs.sort(key=lambda r: not (prior[r.pane] and prior[r.pane].ready is not None))
    refs.sort(key=lambda r: not r.inbox)
    full_scan = trigger in ("manual", "periodic", "bootstrap")
    needs_view = any(state and (state.unread or state.armed) for state in prior.values())
    owners = process.candidates_by_root(refs)
    viewed = visible(server, refs, clients) if needs_view or any(r.inbox for r in refs) else set()
    changes = []
    next_cursor = ""
    for index, ref in enumerate(refs):
        if index and time.monotonic() - start >= budget:
            next_cursor = ",".join(r.pane for r in refs[index:])
            stats.deferred = len(refs) - index
            break
        owner = process.identify(ref, owners[ref.root])
        state = sample(server, ref, owner, prior[ref.pane], ref.pane in viewed,
                       full_scan or bool(cursor), stats, wall, previous, confirmed)
        stats.pending |= bool(state and state.needs_followup)
        commands = updates(ref, prior[ref.pane], state, isinstance(owner, Absent))
        if commands:
            changes.append((ref, owner, commands))
            marks[ref.pane] = state.mark if state else ""

    if changes:
        # Submissions share only this final compare-and-consume section.
        with server.writer(inbox=True):
            fresh = {r.pane: r for r in inventory.read(server, verify=True)}
            snapshot = process.candidates_by_root([fresh[r.pane] for r, *_ in changes if r.pane in fresh])
            batch = []
            for ref, owner, commands in changes:
                current = fresh.get(ref.pane)
                if (not current or current.root != ref.root or current.inbox != ref.inbox
                        or process.identify(current, snapshot[current.root]) != owner):
                    stats.stale += 1
                    continue
                batch.extend([*server.pane_write(ref, commands), ";"])
            # Invalidate the prior snapshot before the first pane mutation, even if interrupted.
            if prior_clean == "1":
                batch[:0] = ["if-shell", "-F", server.guard, "set -s @am_scan_clean 0", ";"]
                prior_clean = "0"
            # if-shell can succeed without running its guarded writes.
            status = ("list-panes", "-a", "-F", "#{pane_id} #{?#{@am_inbox},1,0} " + inventory.field("@am_mark"))
            commit = ()
            # Metadata-only events have no summary call. Commit after the pane status in this batch.
            if clean and not stats.stale and not full_scan and cursor == next_cursor and counts(marks) == totals:
                commit = (";", "if-shell", "-F", server.guard, "set -s @am_scan_clean 1")
                prior_clean = "1"
            try:
                published = server.call(*batch, *status, *commit)
            except TmuxError:
                prior_clean = None
                stats.stale += 1
                published = server.call(*status)
        marks = {}
        for line in published.splitlines():
            pane, inbox, mark = line.split(" ")
            marks[pane] = mark
            stats.pending |= inbox == "1"

    summary = []
    if cursor != next_cursor:
        summary.append(f"set -s @am_cursor {next_cursor}" if next_cursor else "set -su @am_cursor")
    for mark, old, count in zip("WRD", totals, counts(marks)):
        if count != old:
            summary.append(f"set -s @am_{mark} {count}")
    if full_scan:
        summary.append(f"set -s @am_last_scan {int(time.time())}")
    settled = str(int(clean and not stats.stale))
    if prior_clean != settled:
        summary.append(f"set -s @am_scan_clean {settled}")
    server.publish(*summary)
    if cache is not None and not (stats.failures or stats.stale):
        cache.update(confirmed)
    return stats
