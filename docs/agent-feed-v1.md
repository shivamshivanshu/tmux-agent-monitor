# Agent feed v1

`tmux-agent-monitor` owns this client-neutral contract. Each message is a complete snapshot of one tmux server, including hidden panes. Clients consume the same UTF-8 JSON regardless of transport. [The WezTerm transport](wezterm.md) adds base64 and OSC framing. These are outside the JSON payload.

## Contract and test vectors

Use the [summary](fixtures/agent-feed-summary.json) and [detail](fixtures/agent-feed-detail.json) as alternative views of the same snapshot. Older v1 [summary](fixtures/wezterm-summary.json) and [detail](fixtures/wezterm-detail.json) omit both optional fields. The publisher's `tests.test_wezterm_publisher.FramesTest` compares its output with both files. A new client can decode them independently without running tmux. Expect two waiting, one working and one unread. The detail view has seven agents and no omissions.

| Field | Meaning |
|---|---|
| `v` | Integer 1 |
| `server` | Opaque random generation, 24 lowercase hex digits |
| `seq` | Integer 1 through 2^53−1, strictly increasing per generation. Gaps are valid |
| `waiting`, `running`, `unread` | Full nonnegative counts for marks W, R and D |
| `oldest_waiting_s`, `oldest_unread_s` | Greatest elapsed time for that mark, null if absent |
| `oldest_running_s` | Optional maximum working age, null when none are working. If omitted, derive only from complete working coverage |

Detail adds `total` live agent panes, including unmarked ones, `rows` and
`omitted` equal to total minus row count. Linked panes count once. At most
12 rows appear in attention order, oldest waits and unread completions first,
then working, unknown, idle and suspended. Pane number breaks ties.
Transport limits may shorten this priority list or force a summary.
Missing rows imply nothing about completion.

| Row field | Meaning |
|---|---|
| `id` | Opaque incarnation digest scoped to this generation, 24 lowercase hex digits |
| `kind` | `claude` or `codex` |
| `phase` | `waiting`, `working`, `unknown`, `idle` or `suspended` |
| `unread` | Boolean, true only for mark D |
| `reason` | For recognized waits, `approval`, `permission`, `question` or `generic`. Otherwise null |
| `elapsed_s` | Seconds since the recorded phase began |
| `notice_id` | Optional opaque episode ID, 24 lowercase hex digits, unique within a snapshot, only on waiting or unread rows |

Elapsed times use whole wall-clock seconds clamped to 0 through 2147483647.
Zero means just now. An episode ID is scoped to its server generation and persists across heartbeats, reason changes and truncation. A new committed wait or unread completion gets a new ID. Without one, skip episode-specific settlement. Nothing in
the payload names a host, session, pane, command, path, conversation or user.

A summary has no `total`, `rows` or `omitted`. Detail supplies all three. Counts are nonnegative integers. Waiting, running and unread count distinct waiting, working and unread idle rows respectively. They sum to at most `total`. Each visible count must fit its aggregate. Together the missing counts must fit `omitted`. The oldest ages include hidden rows, so each is at least the maximum visible age and equals it when that category is complete. A nonzero count requires an age even when that age is zero, except for legacy running ages. A non-waiting row has a null reason.

Readers that collapse JSON null to absence may treat a missing reason or a missing age for a zero count as null. Unknown optional fields may be ignored. Producers must preserve v1 meanings and types. Incompatible changes require a new version and separate transport identifier. Reject unsupported versions.

## Client behavior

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

Clients may offer user-invoked navigation to an already known view. A snapshot conveys no instructions, credentials, terminal address or destination. Do not infer availability of an agent from a missing detail row or assign a completion identity from a row ID.
