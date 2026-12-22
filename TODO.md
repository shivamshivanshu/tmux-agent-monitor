# Hook reliability follow-up

Found on 2026-12-22 with macOS 27.2.1 arm64, tmux 3.8a and Python 3.14.11.
The Claude and shared bugs are fixed. **Two Codex items are open**, below.
Claude's results and remaining limits are in [TODO_CLAUDE.md](TODO_CLAUDE.md).

## Done

| Bug | Fix | Commit |
|---|---|---|
| Reports timed out when many agents were busy | Hooks read their ancestors through libproc, not `ps` | `df50266` |
| A prompt containing `--help` or `-p` hid the agent | Arguments keep their boundaries on macOS | `df50266` |
| Reload erased status and pending events | Kept when the process still matches | `85d6d57` |
| A slow check disconnected WezTerm or lost an alert | The reservation is released with fresh time, and alerts are confirmed before they are recorded | `8e1d598` |
| Claude cancellation, failed commands and question labels | Each agent declares its own events | `1d06e73` |

These fixes also cover Codex, but only simulated Codex agents were tested.
No live Codex session was run after them.

## Before starting on Codex

- Everything specific to Codex is in [monitor/agents/codex.py](monitor/agents/codex.py): `EVENTS` maps hook
  names to events, `wait_reason` decides whether a request is a wait, `TOAST_EVENT` names the event that may
  toast, and `COMMANDS` lists the subcommands that are not interactive. Avoid Codex branches in shared code.
- When `wait_reason` returns `None`, the hook changes no status and sends no toast.
- The [Codex manifest](plugins/codex/hooks/hooks.json) was left unchanged on purpose. Codex ties trust to each
  hook command, so an edited command needs a new review in `/hooks`.
- Codex sends turn IDs. `TURNLESS_STOP` is false, so a `Stop` without one is ignored.

## Open for Codex

| Priority | Finding | What a user sees |
|---|---|---|
| Medium | [Codex approval ambiguity](#1-codex-approval-ambiguity) | WAIT can appear while approval is automatic |
| Setup | [Missing Codex Interrupt registration](#2-missing-codex-interrupt-registration) | Cancelling a turn can leave stale state |

## 1. Codex approval ambiguity

**Observed limitation.** On the live Mac, `PermissionRequest` moved the
pane to WAIT while an automated review was running. The alert watch
advanced after the one-second grace. `PostToolUse` returned the pane to RUN.
We confirmed state changes, not that macOS displayed a banner. A missing
follow-up can keep the last reported state visible.

A second live pane stayed at WAIT for 28 seconds while its screen said
`Working (10m 01s)`. Codex was running with `--approve-for-me`. To repeat
it, ask for a command that needs approval and runs for 30 seconds or more.

**Reproduce.** Run `python3.14 -m tests.burst --agents 2 --pause 2`, which
holds after the WAIT wave, before `PostToolUse`. Observe the Codex pane
`%1`. The burst test checks marks with desktop delivery off.
For notification coverage use the private PTY harness in
[tests/test_alerts.py](tests/test_alerts.py) with alerts enabled and a
completed baseline. Compare progress before and after the grace deadline.
Check mark, watch and captured OSC 9 count separately.

**Known.** Codex's source runs `PermissionRequest` before the automatic
reviewer or the approval prompt. The payload does not name the reviewer, and
no event reports the decision. This comes from reading the source, not from
logging a live session. `wait_reason` sees only the payload, so it can fix
this only if the payload tells the two cases apart. A grace period would need
a new delay mechanism, because status changes only when a hook fires.
Claude has the same gap after an approval. It avoids an early WAIT by using
its delayed `Notification`, and Codex has no such event that we know of.

**Proposed handling.** First log every hook payload of a live session through
an automatic approval, a manual approval, a denial and Esc. Confirm which lifecycle events the deployed Codex
version emits on auto-approval, denial and cancellation. Prefer an explicit
decision signal when available. Otherwise document the ambiguity and consider
a configurable Codex-only grace period. A longer wait delays real requests
and cannot guarantee zero false alerts. Preserve cancellation on progress
and terminal events, and at most one notification per episode. No screen
parsing.

## 2. Missing Codex Interrupt registration

**Deployment gap.** The local TPM checkout ships seven Codex routes.
The installed Codex hook plugin 1.0.0 contained six, all matching the
checkout. Its missing `Interrupt` command passed a synthetic test using
the checkout's 1.1.0 manifest. The monitor already handles the event, so this
needs an updated installation, not a code change.

**Verify and resolve.** Compare Codex `/hooks` with the
[Codex manifest](plugins/codex/hooks/hooks.json). After publishing the
updated marketplace, refresh the Codex plugin on each host, review the
new command in `/hooks` and restart Codex. Avoid duplicate manual
registrations and never copy trust state. Cancel a running turn and verify
IDLE with no DONE or pending alert. Start a fresh turn and verify RUN.
Updating TPM alone does not update a cached agent manifest.

## Verification after a fix

- Run `python3.14 -m unittest discover -s tests -t .` and the real save and
  restore cases per the [README](README.md#local-verification).
- Run `python3.14 -m tests.bench --seconds 20`. Its four 24-pane cases
  passed with zero timeouts here. It injects inbox entries directly, so
  it skips the hook launcher and process verification.
- Run `python3.14 -m tests.burst` with and without `--attached`.
- Recheck Agent Desk with a scratch WezTerm attachment. The baseline
  showed 12 running, 12 waiting, 12 unread, then 11 after one jump.
  Verify priority rows, omitted counts, summary/detail switching and
  clearing on opt-out or disable. Keep real chat text out of diagnostics.

## Flaky test under load

`test_empty_live_picker_and_literal_cwd` in
[tests/test_resume.py](tests/test_resume.py) passes alone. Ten copies at once
fail about half the time, before and after the 2026-12-22 fixes. The resumed
command is not recorded within four seconds. The cause is not known.

## Possible follow-ups

- **Scan without `ps` on macOS.** A snapshot takes about 45 ms through `ps` and 1.3 ms through libproc, which
  can also list the processes of a terminal. A changed pane takes its second snapshot under the shared inbox lock.
  This removes `bsd_snapshot` and allows one module per platform. libproc hides setuid programs, so check
  agents started below one first.
- **A third agent** needs a `Kind`, a module in `monitor/agents`, a plugin with its manifest, a marketplace
  entry and docs. Shared code still assumes that payload field names match, that the executable is named after
  the `Kind`, and that `CLAUDE_NOTIFY_TOAST_VIA` applies to every agent.
