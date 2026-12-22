# WezTerm publisher v1

The installed monitor can send a server-wide snapshot directly to a
specific interactive tmux terminal. This repository supplies the publisher
only. Each attachment starts off, even after a detach and reattach on the
same tty. Reload and disable revoke all opt-ins.

From the plugin directory, choose one command.

```sh
bin/agent-monitor wezterm summary
bin/agent-monitor wezterm detail
bin/agent-monitor wezterm off
```

The invoking pane must have exactly one interactive viewer. To select
explicitly, check `tmux list-clients -F '#{client_name}'` and append
`--client /dev/pts/3` with the intended client name. Outside tmux also
pass `-S /path/to/socket` before `wezterm`. Up to eight clients may opt in.
Consent follows an attachment across sessions, windows and panes.
Control clients are ineligible. Use only trusted terminals and transports.
No terminal detection or passthrough configuration is required.

A mode change requests an immediate snapshot. A `queued` response means
the monitor saved consent but could not send immediately. A partial or stale
scan must settle first. A blocked receiver stays queued independently
of other clients until a later settled scan. Publication uses committed state, including hidden
agents, without scanning again or changing unread acknowledgement.
Rows changing or a roughly 10-second heartbeat trigger updates. Heartbeats
follow the existing monitor timer or every fifth polling tick.

## Optional alerts

Both publishing and monitor alerts start off. First enable summary or detail on a trusted terminal. Install the [agent hooks](../README.md#agent-hooks) and check that only hooks using this updated monitor send alerts. Disable unrelated notifiers yourself. The monitor cannot detect them. Then choose one attached client per tmux server.

```sh
bin/agent-monitor alerts on --confirm-hooks
# For multiple viewers, append --client /dev/pts/3
bin/agent-monitor alerts off
bin/agent-monitor alerts restore-hooks
```

`on` silences the updated hooks on this server while they continue to report state. The first full scan after opt-in silently records existing requests, including pending waits whose owner cannot yet be verified. The first wait recovered after a period of uncertainty stays silent, even if progress and another request arrived during that gap. A new WAIT must persist for one second. Repeated requests and reason changes preserve the original deadline. Progress or a fresh prompt followed by another WAIT starts a new grace period, even between scans. Stop, Interrupt and SessionEnd cancel the wait. Before sending, the monitor verifies the same active process, unchanged record and empty event inbox. Simultaneous requests share one OSC 9 notification. Hidden panes count even when their rows do not fit the snapshot. The notification carries fixed text only. Agent Desk never creates a toast from status data.

`off` stops monitor alerts. It leaves hook ownership unchanged. Detach, publishing off for the recipient, reload or disable also revoke the destination. After handoff, hooks stay silent until `restore-hooks`, which also stops monitor alerts and works after disable. Hooks outside tmux are unaffected. Use `off` before selecting another client. A new server starts with the original hook routing.

Delivery is best effort. An uncertain identity, monitoring gap of 30 seconds, busy terminal or interrupted send can suppress a request. The monitor never retries a toast, but a request it could not verify in time stays due for the next check. The hook filters [explicit Codex automatic review](../README.md#codex-automatic-review) before WAIT or either alert route. Automatic review selected only in settings can still trigger a toast. Use a trusted terminal path, since terminal escapes do not authenticate senders.

## Wire format

A single plain OSC 1337 sequence carries the variable. ESC and BEL denote
bytes 0x1b and 0x07. The value is standard padded base64 of compact UTF-8
JSON, without line breaks, at most 3072 encoded bytes.

```text
ESC ]1337;SetUserVar=TMUX_AGENT_DESK_V1=<value> BEL
```

The payload follows the [agent feed v1 contract](agent-feed-v1.md), including its reference fixtures, validation and freshness rules. An empty value clears this attachment.

## Delivery limits

On macOS the publisher budgets 1,024 bytes for a complete terminal write,
including the OSC prefix and terminator. Counts cover the whole server.
Detail keeps the longest prefix of priority rows that fits and includes
the rest in `omitted`. If no row fits, it sends a summary. The queue
check is advisory because another writer can fill it before the write.

If the macOS queue lacks space or a write would block before sending any
bytes, the monitor waits 5 ms and retries a snapshot or clear once. It
rechecks consent and the terminal before retrying. A timed operation
needs at least 55 ms left in its shared 250 ms budget to start the wait.
Persistent pressure defers a snapshot to the next settled scan. A clear
is best effort and is never retried after consent ends.

Off, detail downgrade, reload and disable attempt a verified empty-value
clear. There is no write to a detached tty. The monitor checks attachment,
owner and device before each nonblocking write through the same open descriptor.
A detach can still race the final check because tmux clients do not take the
monitor's writer lock. Terminal output may interleave. Backpressure or
hangup can lose frames. A positive short write can leave an unterminated
OSC. A short or interrupted write revokes that attachment until a new opt-in.
A timeout before a write or after a complete one keeps it, except while opting out. No continuation
is sent. Transport and GUI behavior need separate testing on the actual
Mac, SSH or mosh setup.
