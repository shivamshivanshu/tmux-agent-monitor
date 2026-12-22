# Hook reliability follow-up

Found on 2026-12-22 with macOS 27.2.1 arm64, tmux 3.8a and Python 3.14.11.
The Claude and shared fixes are in place. See [Codex verification](#codex-verification) for the launch policy and per-host setup.
Claude's results and remaining limits are in [TODO_CLAUDE.md](TODO_CLAUDE.md).

## Done

| Bug | Fix | Commit |
|---|---|---|
| Reports timed out when many agents were busy | Hooks read their ancestors through libproc, not `ps` | `df50266` |
| A prompt containing `--help` or `-p` hid the agent | Arguments keep their boundaries on macOS | `df50266` |
| Reload erased status and pending events | Kept when the process still matches | `85d6d57` |
| A slow check disconnected WezTerm or lost an alert | The reservation is released with fresh time, and alerts are confirmed before they are recorded | `8e1d598` |
| Claude cancellation, failed commands and question labels | Each agent declares its own events | `1d06e73` |

## Codex verification

- `PermissionRequest` used to leave automatic review at WAIT for the duration
  of a command. The [launch policy](README.md#codex-automatic-review) now
  filters these requests before both alert routes. Codex sends no reviewer
  decision in the hook. Settings-only or in-session reviewer changes remain
  ambiguous. A longer grace period cannot disambiguate slow commands.
- To reproduce, run the same command needing approval in a manual launch and
  with `--approve-for-me`. Hold the prompt or run the command for 30 seconds.
  Expect WAIT only in the manual pane. With a subscribed terminal and alerts
  enabled, expect an approval toast only for the manual request.
- The 1.0.0 Codex cache lacked `Interrupt`. Refresh the hook plugin separately
  from TPM on each host. Verify [all seven routes](plugins/codex/hooks/hooks.json)
  in `/hooks`, review trust and restart Codex. Cancel a turn and expect IDLE
  without DONE or a pending alert. A new prompt should show RUN.
- Scratch tests cover both toast and status paths, cancellation and restart
  of work. A live manual approval and Esc still need verification after trust.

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
