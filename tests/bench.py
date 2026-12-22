"""Synthetic benchmark. Linux CPU includes tmux and its jobs, excluding pane workloads."""

import argparse
import math
import os
import statistics
import sys
import time
from pathlib import Path

from monitor.model import Event

from .support import ROOT, Scratch, eventually


def ticks(pid: int, panes: set[int]) -> int:
    base = Path(f"/proc/{pid}")
    children = base / f"task/{pid}/children"
    before = children.read_text()
    live = sum(ticks(child, panes) for child in map(int, before.split()) if child not in panes)
    fields = (base / "stat").read_text().rsplit(")", 1)[1].split()
    # Reaping moves a child's CPU into its parent's cutime/cstime.
    if children.read_text() != before:
        raise ProcessLookupError
    return live + sum(map(int, fields[11:15]))


def cpu(pid: int, panes: set[int]) -> float:
    if not sys.platform.startswith("linux"):
        return float("nan")
    for _ in range(10):
        try:
            return ticks(pid, panes) / os.sysconf("SC_CLK_TCK")
        except ProcessLookupError, FileNotFoundError:
            continue
    raise RuntimeError("unstable tmux process tree")


def distribution(values: list[float]) -> str:
    if not values:
        return "-"
    p95 = sorted(values)[math.ceil(len(values) * 0.95) - 1]
    return f"{statistics.median(values):.3f}/{p95:.3f} (n={len(values)})"


def measure(case: str, seconds: int, popup: bool) -> None:
    s = Scratch()
    try:
        s.start()
        sessions = 12 if case == "many" else 3
        panes = 24 // sessions
        count = {"idle": 0, "many": 12}.get(case, 6)
        for i in range(1, 24):
            if i % panes:
                s.run("new-window", "-dt", "$" + str(i // panes) + ":", "sleep 600")
            else:
                s.run("new-session", "-ds", f"project{i}", "sleep 600")
        agents = []
        for n in range(count):
            pane = "%" + str((n % sessions) * panes + n // sessions)
            if n < (12 if case == "many" else 2):
                (s.home / (pane + ".stream")).touch()
            s.agent("codex", "fixture", pane)
            agents.append(pane)
        noise = s.home / "noise"
        noise.write_text("unrelated build")
        noise.with_suffix(".stream").touch()
        s.run("respawn-pane", "-kt", "%23", "python3", str(ROOT / "tests/fixture.py"), str(noise))
        client = None if case == "detached" else s.attach()
        if client:
            s.run("select-window", "-t", "@1")
        pid = int(s.run("display", "-p", "#{pid}"))
        roots = set(map(int, s.run("list-panes", "-a", "-F", "#{pane_pid}").split()))
        baseline = cpu(pid, roots)
        time.sleep(seconds)
        after = cpu(pid, roots)
        s.run("set", "-g", "@agent-monitor-diagnostics", "on")
        s.cli("install")
        eventually(lambda: s.run("show", "-sqv", "@am_last_scan"))
        for pane in agents:
            s.enqueue(Event.PROMPT, pane)
        s.cli("scan")
        time.sleep(2)
        samples: dict[str, list[float]] = {"W": [], "D": [], "popup": []}
        failures = 0
        before = cpu(pid, roots)
        start = time.monotonic()
        index = 0
        while time.monotonic() - start < seconds:
            if popup and client and index % 3 == 0:
                client.read(0.01)
                opened = time.monotonic()
                client.send(b"\x02G")
                try:
                    eventually(lambda: b"Agents" in client.read(0.02), timeout=1)
                    samples["popup"].append(time.monotonic() - opened)
                    client.send(b"q")
                    time.sleep(0.15)
                except AssertionError:
                    failures += 1
                    client.send(b"\x1b")
            if not count:
                time.sleep(6)
                index += 1
                continue
            turn = str(index // 2 + 1)
            mark, event = (("W", Event.REQUEST), ("D", Event.STOP))[index % 2]
            if index and event == Event.REQUEST:
                s.enqueue(Event.PROMPT, turn=turn)
            now = time.monotonic()
            s.enqueue(event, turn=turn, wake=True)
            try:
                eventually(lambda: s.run("display", "-pt", "%0", "#{@am_mark}") == mark, 5)
                samples[mark].append(time.monotonic() - now)
            except AssertionError:
                failures += 1
            index += 1
            time.sleep(0.6)
        end = cpu(pid, roots)
        elapsed = time.monotonic() - start
        print(case, s.run("display", "-p", "#{version} #{@am_backend}"),
              f"duration={elapsed:.2f}", "timeouts", failures, flush=True)
        print(case, f"core-s unloaded {after-baseline:.2f} loaded {end-before:.2f}",
              f"increment {100*((end-before)/elapsed-(after-baseline)/seconds):.2f}%", flush=True)
        for name, sample in samples.items():
            print(case, name, distribution(sample), flush=True)
        print(case, s.run("display", "-p", "launches=#{@am_launches} scans=#{@am_scans} "
                          "stale=#{@am_stale} "
                          "elapsed_ms=#{@am_elapsed_ms} deferred=#{@am_deferred}"), flush=True)
        s.cli("disable")
    finally:
        s.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--case", choices=("idle", "mixed", "detached", "many"))
    parser.add_argument("--scan-only", action="store_true")
    args = parser.parse_args()
    for case in [args.case] if args.case else ["idle", "mixed", "detached", "many"]:
        measure(case, args.seconds, not args.scan_only)
