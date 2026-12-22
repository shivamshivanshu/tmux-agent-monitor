# Hook reliability follow-up

Reproduced on 2026-12-22 at `65953bb` with macOS 27.2.1 arm64, tmux 3.8a,
Python 3.14.11 and WezTerm 20261121-002403-ee6f3044. The fixes below are
proposals. Run the examples from the repository root. No live agent
conversation or network request is needed for the two defect reproducers.

| Priority | Finding | What a user sees |
|---|---|---|
| High | [Detached reports time out](#1-detached-reports-time-out) | WAIT, RUN or DONE can stick until another accepted event |
| Medium | [Quoted prompt hides an agent](#2-quoted-prompt-hides-an-agent) | An interactive agent can disappear from the list |
| Medium | [Codex approval ambiguity](#3-codex-approval-ambiguity) | WAIT can appear while approval is automatic |
| Setup | [Missing Codex Interrupt registration](#4-missing-codex-interrupt-registration) | Cancelling a turn can leave stale state |

## Related Claude findings

Read the [Claude stress report](TODO_CLAUDE.md) alongside this list.
Its first four cases cover cancellation or denial leaving stale marks,
delayed WAIT, questions mislabeled as approvals, and reload losing live
state. Its fifth case overlaps the Codex approval ambiguity below.
Treat it as one investigation. We observed the hook transition, but
the duration of a long automatically approved command still needs a
controlled test.

For the combined implementation, test delivery under load first. Then
validate both agents' event mappings, manifest upgrades and cancellation.
For reload, distinguish a still-verified owner from a replacement. Keep
the agreed IDLE default for a newly discovered agent with no events.
Recheck notification deduplication across all changes.

## 1. Detached reports time out

**Reproduce.** Run the [burst test below](#burst-test) with eight synthetic
agent processes, half Claude and half Codex, on one scratch server. Each
wave releases the hook commands together. They run in new OS sessions
without a controlling terminal. This differs from simply detaching a tmux
client. Repeat if necessary, since contention depends on host load.

**Expected.** For each of three turns all panes converge to WAIT, then RUN,
then unseen DONE. The status after a burst must reflect the last accepted
event for that turn. Independent panes should make progress concurrently.

**Observed.** With the installed 1.0.0 hook commands, 7 of 9 waves still
had at least one incorrect mark five seconds after the last child returned.
The exact reproducer below failed in 4 of 9 waves on a separate run.
Both runs recovered by the final wave. A single missed prompt can also
cause a later event to be rejected, so these counts measure stale waves.

| Separate instrumented runs | Reports reaching write | Final states |
|---|---:|---|
| 8 agents, detached hooks | 45/48 | Later reports masked earlier drops |
| 8 agents, hooks retained their terminal | 48/48 | Correct |
| 2 agents, detached hooks | 48/48 | Correct |

**Mechanism.** [notify.main](monitor/notify.py) timestamps the event.
[report.submit](monitor/report.py) has three seconds from that timestamp.
It calls [process.reporter](monitor/process.py) before taking the shared
inbox lock and again while holding it. On Darwin a detached hook can be
absent from the terminal-scoped process list. The fallback enumerates the
user's processes. Repeating that lookup inside the lock serializes unrelated
panes. In a traced run a prompt acquired the lock at 2.966 s and timed out
at 3.003 s during revalidation. Another request expired waiting for the
lock. The launcher deliberately exits successfully on reporting errors.
A successful hook exit alone cannot establish delivery.

**Proposed fix.** First bound the expensive work in the critical section.
Look up only the reporting process and its ancestor chain when the terminal
lookup misses. Revalidate the server epoch, pane root, process identity,
foreground group, session, turn and revision at the write. Keep the scanner's
compare-and-consume guarantee. If contention remains, evaluate per-pane
locking with a consistent ordering for multi-pane scans. Add opt-in aggregate
timeout counters by stage. Keep the existing deadline and never replay a
desktop alert. Increasing the deadline alone would still serialize work.

**Regression gate.** Measure both per-event acceptance and final pane marks
at 2, 4 and 8 agents. Include concurrent scans, stale revisions, nested
agents, PID replacement, stop and detach. Intentionally coalesced events
must be distinguishable from timeouts. No lost final events or extra alerts.

## 2. Quoted prompt hides an agent

**Reproduce on macOS.** These dummy agents only sleep. The last case is a
control. Each prompt is passed as one argument.

```sh
python3.14 - <<'PY'
import subprocess, sys, tempfile, time
from pathlib import Path
from monitor.process import bsd_snapshot
with tempfile.TemporaryDirectory() as tmp:
    for name, prompt in [("codex", "explain --help here"), ("claude", "explain -p here"),
                         ("codex", "ordinary prompt")]:
        script = Path(tmp) / name
        script.write_text("import time; time.sleep(10)")
        child = subprocess.Popen([sys.executable, str(script), prompt])
        try:
            time.sleep(.15)
            proc = bsd_snapshot(timeout=2)[child.pid]
            print(name, prompt, proc.kind, proc.headless)
        finally:
            child.terminate()
            child.wait()
PY
```

**Observed.** The first two return `kind=None, headless=True`. The control
returns `codex, False`. All three should be interactive. This reproduces the
process classifier error without submitting any prompts to a model.

**Mechanism.** [bsd_snapshot](monitor/process.py) splits the flattened
`ps` arguments on whitespace. [recognize](monitor/process.py) treats
`--help` as a flag and [Claude's headless check](monitor/agents/claude.py)
treats `-p` as print mode. These words came from the prompt. This happens
before screen output or lifecycle hooks can influence state.

**Proposed fix.** Use an argument-boundary-preserving macOS process API for
candidate agents only. Validate the process identity across the lookup and
handle absent, truncated or unreadable arguments explicitly. Keep Linux's
NUL-delimited path. Never log or persist prompts, raw arguments or environment
data. Keep genuine `codex --help`, `codex exec` and `claude -p` excluded.
Test quoted prompts, spaces in launcher paths and wrappers as well.

## 3. Codex approval ambiguity

**Observed limitation.** On the live Mac, `PermissionRequest` moved the
pane to WAIT while an automated review was running. The alert watch
advanced after the one-second grace. `PostToolUse` returned the pane to RUN.
We confirmed state changes, not that macOS displayed a banner. A missing
follow-up can keep the last reported state visible.

**Reproduce.** Run the burst test with `AGENTS=2` and add a two-second
pause after the WAIT wave, before `PostToolUse`. Observe the Codex pane
`%1`. The default burst script checks marks with desktop delivery off.
For notification coverage use the private PTY harness in
[tests/test_alerts.py](tests/test_alerts.py) with alerts enabled and a
completed baseline. Compare progress before and after the grace deadline.
Check mark, watch and captured OSC 9 count separately.

**Proposed handling.** Confirm which lifecycle events the deployed Codex
version emits on auto-approval, denial and cancellation. Prefer an explicit
decision signal when available. Otherwise document the ambiguity and consider
a configurable Codex-only grace period. A longer wait delays real requests
and cannot guarantee zero false alerts. Preserve cancellation on progress
and terminal events, and at most one notification per episode. No screen
parsing.

## 4. Missing Codex Interrupt registration

**Deployment gap.** The local TPM checkout ships seven Codex routes.
The installed Codex hook plugin 1.0.0 contained six, all matching the
checkout. Its missing `Interrupt` command passed a synthetic test using
the checkout's 1.1.0 manifest. Claude's six routes matched.

**Verify and resolve.** Compare Codex `/hooks` with the
[Codex manifest](plugins/codex/hooks/hooks.json). After publishing the
updated marketplace, refresh the Codex plugin on each host, review the
new command in `/hooks` and restart Codex. Avoid duplicate manual
registrations and never copy trust state. Cancel a running turn and verify
IDLE with no DONE or pending alert. Start a fresh turn and verify RUN.
Updating TPM alone does not update a cached agent manifest.

## Burst test

Use Python 3.14 with tmux on PATH. This uses the checkout's manifests and
disposable homes and sockets. The 2026-12-22 installed commands were
identical for the events exercised. Run as written for the stress case.
Set `export AGENTS=2` for the smaller control or `export DETACHED=0`
for terminal-attached hooks. An assertion reports any incorrect waves
after all three turns. Unset both variables before repeating the
default case. Run one load test at a time on hosts with limited PTYs.

```sh
python3.14 - <<'PY'
import json, os, sys, time
from pathlib import Path
from tests.test_report import Delivery, eventually
from monitor import inventory
from monitor.tmux import Server

n = int(os.getenv("AGENTS", "8"))
detached = os.getenv("DETACHED", "1") == "1"
case = Delivery("test_installed_dispatch_with_and_without_tty_and_nested_metadata")
case.setUp()
s = case.s
try:
    panes = {f"%{i}": ("codex" if i % 2 else "claude") for i in range(n)}
    for pane, kind in panes.items():
        if pane != "%0":
            s.run("new-window", "-d", "sleep 300")
        case.agent(kind, pane)
    s.run("set", "-g", "@agent-monitor-side-start", "off")
    s.cli("install")
    s.wait_for_bootstrap()
    server = Server.connect(s.socket)
    mismatches = []
    for turn in range(1, 4):
        for mark, events in [("W", ["UserPromptSubmit", "wait"]),
                             ("R", ["PostToolUse"]),
                             ("D", ["wait", "PostToolUse", "Stop"])]:
            gate = s.home / f"go-{turn}-{mark}"
            done = []
            for pane, kind in panes.items():
                root = Path.cwd() / "plugins" / kind
                hooks = json.loads((root / "hooks/hooks.json").read_text())["hooks"]
                calls = []
                for name in events:
                    if name == "wait":
                        name = "PermissionRequest" if kind == "codex" else "Notification"
                    data = dict(hook_event_name=name, session_id="test-"+pane, turn_id=str(turn))
                    if name == "Notification":
                        data["notification_type"] = "permission_prompt"
                    calls.append((hooks[name][0]["hooks"][0]["command"], json.dumps(data)))
                script = s.home / f"burst-{pane}.py"
                script.write_text(f"""import os, subprocess, time
from pathlib import Path
env = dict(os.environ, CLAUDE_PLUGIN_ROOT={str(root)!r},
           TMUX_AGENT_MONITOR_DIR={str(Path.cwd())!r}, TMUX_AGENT_MONITOR_PYTHON={sys.executable!r})
while not Path({str(gate)!r}).exists():
    time.sleep(.01)
for command, payload in {calls!r}:
    subprocess.run(["sh", "-c", command], env=env, input=payload, text=True,
                   check=True, timeout=6, start_new_session={detached})
""")
                done.append(s.dispatch(pane, f"exec(open({script.name!r}).read())"))
            gate.touch()
            eventually(lambda: all(p.exists() for p in done), timeout=25)
            def actual():
                return {r.ref.pane: r.state.mark for r in inventory.rows(server)}
            try:
                eventually(lambda: actual() == dict.fromkeys(panes, mark), timeout=5)
            except AssertionError:
                mismatches.append((turn, mark, actual()))
            print(turn, mark, actual(), flush=True)
    print("mismatched waves", len(mismatches), "of 9")
    assert not mismatches, mismatches
finally:
    case.doCleanups()
PY
```

## Verification after the fixes

- Run `python3.14 -m unittest discover -s tests -t .` and the real save and
  restore cases per the [README](README.md#local-verification).
- Run `python3.14 -m tests.bench --seconds 20`. Its four 24-pane cases
  passed with zero timeouts here. It injects inbox entries directly, so
  it skips the failing launcher and process verification path.
- Repeat the burst test with hooks attached and detached. Record timeouts
  by stage and use fresh identities for replacement tests.
- Recheck Agent Desk with a scratch WezTerm attachment. The baseline
  showed 12 running, 12 waiting, 12 unread, then 11 after one jump.
  Verify priority rows, omitted counts, summary/detail switching and
  clearing on opt-out or disable. Keep real chat text out of diagnostics.
