# Benchmarks

Benchmark cases compare unloaded and loaded intervals on the same scratch server.
The default includes interactive popup trials. Use `--scan-only` to isolate scans.
Linux core-seconds include tmux, live monitor jobs and reaped children. The timing samples are
median/p95 seconds. The current benchmark queues synthetic
hook events in the pane inbox and times the wakeup through publication.
It excludes the agent hook launcher and uses independent noisy pane output.
The historical measurements below predate hook-only state tracking.

## Session sidebar release

Measured on Linux, tmux 3.8a, Python 3.9, using the same 24-pane mixed
and idle cases as above, 60 seconds unloaded then at least 60 seconds
loaded. The sidebar and picker were closed. The new measurement counts
the live scan worker and its subprocesses as well as tmux and reaped
children. Pane workloads are excluded. The host was shared, with no CPU
pinning or frequency controls. Treat these as local measurements.

| Workload | Original CPU | New CPU | WAIT p95 | DONE p95 | Worker launches |
| --- | ---: | ---: | ---: | ---: | ---: |
| Idle, noisy build | 1.42% | 0.52% | — | — | 1 |
| Six agents, two streaming | 12.90% | 5.50% | 0.344 s | 1.499 s | 1 |

CPU is the additional share of one core. The original scanner launched
69 times in the mixed run. The new scanner keeps one Python interpreter
warm and reads pane and client metadata in a single tmux command.

Both workloads had zero timeouts. Mixed detection medians were 0.302 s for
WAIT and 1.493 s for DONE, with 20 samples each. Idle meets the 1% target.
Mixed CPU remains above the 5% target. These runs measure background scanning
before the final save-visibility and picker cleanup changes, with no saves or
popup interactions.

## Measurements on Rocky Linux 9.5 before the optional hooks

Python 3.9.21, tmux 3.8a and 3.7b, 21 Dec 2026. Both servers passed all 41
tests, including the offline TPM test.
The timing workload uses synthetic Codex processes, independent of real CLI
configuration. macOS, real agent dialogs and SSH latency remain unverified.

Each case used a separate scratch server with 24 panes. The six cases ran
concurrently. Each had a 60 s unloaded interval followed by at least 60 s
loaded. Times are median/p95 seconds from changing the fixture to observing
the marker or first picker heading. W means waiting and D means unread.
CPU columns give unloaded/loaded core-seconds and the incremental percentage
of one core. Worker counts include bootstrap and warmup. All runs recorded
zero stale discards, deferred samples, capture failures and timeouts.

| tmux | Case | W | D | Picker | CPU seconds | Extra CPU | Launches | Captures |
|---|---|---|---|---|---|---:|---:|---:|
| 3.8a | Idle, noisy build | — | — | — | 0.05/0.64 | 0.98% | 8 | 0 |
| 3.8a | Six agents | .323/.386 | 1.457/1.499 | — | .13/7.46 | 12.07% | 69 | 165 |
| 3.8a | Six, detached | .303/.386 | 1.476/1.501 | — | .12/6.67 | 10.78% | 69 | 163 |
| 3.8a | Twelve streaming | .302/.388 | 1.498/1.503 | — | .33/9.21 | 14.62% | 69 | 816 |
| 3.8a | Six plus picker | .303/1.030 | 1.495/2.188 | .141/.141 | .13/9.80 | 16.10% | 81 | 177 |
| 3.7b | Six plus picker | .345/2.127 | 2.559/2.564 | .141/.141 | .11/7.00 | 11.44% | 53 | 318 |

The mixed load exceeds the 5% CPU target even without popups. Cold Python
imports alone measured about 42 ms of CPU per scan. Idle CPU is borderline
and exceeded 1% on an earlier run. The 750 ms scan budget is a soft cutoff
between panes. Process enumeration and final validation can extend a pass.
The picker timings include polling granularity, with 12 opens on 3.8a and
nine on 3.7b. Results depend on the host and workload.

To repeat with a specific tmux binary, put it first on PATH under the name
tmux for both the test process and its children. Run each case separately for
less host contention.

```sh
for mode in idle mixed detached many; do
    python3 -m tests.bench --case "$mode" --scan-only
done
python3 -m tests.bench --case mixed
```
