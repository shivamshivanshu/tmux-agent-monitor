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

## Wire format

A single plain OSC 1337 sequence carries the variable. ESC and BEL denote
bytes 0x1b and 0x07. The value is standard padded base64 of compact UTF-8
JSON, without line breaks, at most 3072 encoded bytes.

```text
ESC ]1337;SetUserVar=TMUX_AGENT_DESK_V1=<value> BEL
```

[Summary fixture](fixtures/wezterm-summary.json) and
[detail fixture](fixtures/wezterm-detail.json) show the decoded objects.

| Field | Meaning |
|---|---|
| `v` | Integer 1 |
| `server` | Opaque random generation, 24 lowercase hex digits |
| `seq` | Integer 1 through 2^53−1, strictly increasing per generation. Gaps are valid |
| `waiting`, `running`, `unread` | Full nonnegative counts for marks W, R and D |
| `oldest_waiting_s`, `oldest_unread_s` | Greatest elapsed time for that mark, null if absent |

Detail adds `total` live agent panes, including unmarked ones, `rows` and
`omitted` equal to total minus row count. Linked panes count once. At most
12 rows appear in attention order, oldest waits and unread completions first,
then working, unknown, idle and suspended. Pane number breaks ties.
Oversize detail falls back to the whole summary. Missing rows imply nothing
about completion.

| Row field | Meaning |
|---|---|
| `id` | Opaque incarnation digest scoped to this generation, 24 lowercase hex digits |
| `kind` | `claude` or `codex` |
| `phase` | `waiting`, `working`, `unknown`, `idle` or `suspended` |
| `unread` | Boolean, true only for mark D |
| `reason` | For recognized waits, `approval`, `permission`, `question` or `generic`. Otherwise null |
| `elapsed_s` | Seconds since the recorded phase began |

Elapsed times use whole wall-clock seconds clamped to 0 through 2147483647.
Zero means just now. No completion occurrence ID is available. Nothing in
the payload names a host, session, pane, command, path, conversation or user.

## Receiving and failure handling

Treat terminal output as **untrusted display data**. Reject malformed,
oversized, out-of-range and unsupported frames. Never use these fields to
authorize actions, inject keys, change focus or trigger alerts.

Check sequence per source pane and generation. Ignore duplicates and
regressions. Each snapshot shares one sequence across clients. Group by
server and use only detail from the same sequence as the latest fresh counts.
A worker restart or zero recipients preserves the generation. A monitor
reload or sequence reset requires a new generation.

Expire after 30 seconds from fresh local receipt, including across sleep.
Rereading a saved variable never renews it. On expiry, empty value or
disconnect, hide urgency and show unavailable. Treat loss as missing
information, never as idle or done.

Off, detail downgrade, reload and disable attempt a verified empty-value
clear. There is no write to a detached tty. The monitor checks attachment,
owner and device before one nonblocking write through the same open descriptor.
A detach can still race the final check because tmux clients do not take the
monitor's writer lock. Terminal output may interleave. Backpressure or
hangup can lose frames. A positive short write can leave an unterminated
OSC. A short or interrupted write revokes that attachment until a new opt-in. No continuation
is sent. Transport and GUI behavior need separate testing on the actual
Mac, SSH or mosh setup.
