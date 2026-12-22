# tmux-agent-monitor

Find Claude Code and Codex panes across sessions on one tmux server.
The panel opens automatically and shows each agent on its own row. Press
**prefix + B** to toggle it or **prefix + A** to jump to the next agent
that needs attention. The monitor leaves the tmux status line unchanged.

WAIT means an agent needs input. RUN means it is working. DONE means a
turn ended while you were away. Check the output for success or failure.

## Quickstart

Requires tmux 3.7+ and Python 3.14+ with curses. If `python3` does not
meet that requirement, export [`TMUX_AGENT_MONITOR_PYTHON`](INSTALL.md#choosing-python)
before starting tmux and your agents.

With [TPM](https://github.com/tmux-plugins/tpm), put this before TPM starts
in your tmux configuration.

```tmux
# -----BEGIN----- tmux-agent-monitor
set -g @plugin 'shivamshivanshu/tmux-agent-monitor'
set -g @agent-monitor-side-position 'right'
# Optional, requires the agent hooks
# set -g @agent-monitor-resume 'manual'
# -----END----- tmux-agent-monitor
```

Reload your configuration and press **prefix + I** to install. Use
**prefix + B** to hide or reopen the sidebar.

[Copy the full Quickstart configuration](INSTALL.md#quickstart) for panel
sizing, startup, key bindings and tmux-resurrect.

**Install the [agent hooks](#agent-hooks) on each host for RUN, WAIT and DONE.**
Until the first status event, a verified agent appears as IDLE. Hooks also
send desktop notifications unless you hand them off to an explicitly selected
[monitor attachment](docs/wezterm.md#optional-alerts).

## Controls

Use your existing tmux prefix, followed by one uppercase key.

| Key | Action | Setting suffix |
| --- | --- | --- |
| A | Cycle oldest waiting requests, then unseen completions | attention |
| B | Toggle the panel, including during filtering | side |
| G | Open the wide picker | picker |
| J / K | Next / previous agent by stable ID | next / previous |
| V | Preview the last 20 visible rows, starting with another agent | peek |
| Q | Return to the pane where the chain of jumps started | back |
| N | Name the current agent, blank to reset | label |

In either list, press **a** to toggle the **WAIT + DONE** filter. It works
with text search and session grouping. A selected WAIT row shows whether the
agent needs approval, permission or an answer when the request is identifiable.
A selected UNKNOWN row gives the reason detection failed. The list also shows
time in the current state and adds session IDs to distinguish duplicate rows.

With tmux mouse support enabled, click an agent row to jump or use the
wheel to move the highlight. Scrolling over the sidebar keeps focus in your
work pane. Saved chats still require Enter. The monitor leaves your mouse
bindings unchanged.

Use j/k or arrows, Enter to jump, / to search, Tab to group by
session, v to preview, n to name and ? for help. Escape or q dismisses in
command mode. The side popup owns keyboard input while open. Ctrl-letter and
single-character prefixes support the repeat-to-close chord. Preview refreshes
at most twice a second and never acknowledges the target. Naming accepts up to
48 display cells. The picker looks up project and branch locally on demand.

Navigation targets the invoking client. Clients on the same session share the
active window. Two sessions linked to the same window can also share the
active split. The server counts each physical pane once. The first successful
jump records an origin for that client until Q, disconnect, reload or disable.

### Follow the session with a sidebar

By default, a 34-column panel opens on the right and leaves focus on your
work. It follows the session's active window. Use normal pane navigation
to enter it. When multiple interactive
clients select the sidebar, it ignores typing until only one selects it.
Enter jumps to an agent without turning off the sidebar. A jump from the
sidebar uses the last live work pane in that window for Q when available,
preserving any existing return location. A jump to another session leaves
each session's own sidebar setting in effect.

Toggle it off from any pane with **prefix + B**, or press q or Escape at the
top of the list. Killing the pane also turns it off. Reloading in session mode
keeps the toggle. Switching to `@agent-monitor-side-mode popup` or disabling
the monitor clears it.

The sidebar hides while detached, zoomed, too narrow, linked
to another session, or using synchronized panes. It returns on a safe window
after the next scan. Splitting resizes applications and can redraw them. The
monitor restores the previous layout when the pane geometry is unchanged.
Enable [tmux-resurrect integration](INSTALL.md#saving-layouts) to omit the
panel from manual and automatic saves.

When the sidebar is the only other pane, zoom keeps it hidden behind your
work. Removing it leaves one pane, which tmux cannot keep zoomed. Switching
windows, reloading, disabling the plugin or making the window ineligible can
therefore clear zoom in this case.

## Configuration

Set these global options before TPM starts and reload. With default sizing,
the window needs 115 columns for the sidebar, border and work panes.

| Option | Default | Values |
| --- | --- | --- |
| `@agent-monitor-side-mode` | `session` | `popup` or `session` |
| `@agent-monitor-side-position` | `right` | `left` or `right` for either side view |
| `@agent-monitor-side-width` | `34` | 20–120 columns, session mode |
| `@agent-monitor-min-work-width` | `80` | 20–500 work columns, session mode |
| `@agent-monitor-side-start` | `on` | `off` keeps the panel closed in new sessions |
| `@agent-monitor-resurrect` | `off` | `on` hides the sidebar for supported saves |
| `@agent-monitor-resume` | `off` | `manual` or `auto` enables [exact chat resume](#resume-a-chat) |
| `@agent-monitor-resume-claude` | `claude` | [Command](#resume-a-chat) that receives `--resume UUID` |
| `@agent-monitor-resume-codex` | `codex` | [Command](#resume-a-chat) that receives `resume UUID` |
| `@agent-monitor-diagnostics` | `off` | `on` enables scan counters |

Set `@agent-monitor-key-<suffix>` to change a key, for example
`set -g @agent-monitor-key-side X`. Key suffixes are in the table. Choose A–Z except M, or `none`. Occupied keys
are skipped. Check `doctor` for conflicts. If your existing config sets
`@agent-monitor-side-start off`, change it to `on` for automatic startup.

## Resume a chat

This is opt-in. Enable `@agent-monitor-resume manual` and install the
[agent hooks](#agent-hooks). From the plugin directory inside tmux,
run `bin/agent-monitor resume save`. Press **prefix + G**, then **r**,
even if there are no live agents. Select a saved chat with j/k or arrows.
Escape returns to the live list. Enter opens a new window in your session
and runs `codex resume UUID` or `claude --resume UUID` in the saved directory.
The CLI decides whether the chat is still available. A stale selection,
missing executable, missing directory or CLI exit leaves a login shell.

To keep your usual flags, set the command that receives those arguments.
It is split like a shell command but runs without a shell. If it cannot be
parsed or found, the pane shows the reason and leaves a login shell. The
plain CLI never runs in its place. To use an alias, start an interactive
shell yourself:

```tmux
set -g @agent-monitor-resume-codex 'codex --search'
set -g @agent-monitor-resume-claude 'zsh -ic "my-alias \"$@\"" my-alias'
```

There is one latest snapshot per user and state directory across servers.
A [protected save](INSTALL.md#saving-layouts) also replaces it, including
when it finds zero chats. Choose `auto` to resume in newly created panes on
a compatible protected restore and restore each session's sidebar choice
at the currently configured edge. A standalone save makes the snapshot
manual-only until the next protected save. Invalid modes act like `off`.

The monitor accepts standard UUIDs from top-level `SessionStart` and
`UserPromptSubmit` events after verifying the foreground agent. A matching
`SessionEnd` or missing or malformed ID clears the association. An event
missed entirely can leave the last ID stale. A reload keeps known chats.
After enabling resume or reopening a Codex chat, submit a prompt in it before
saving.
Suspended, linked and unverified panes are skipped.

**Privacy.** Enabling resume stores raw UUIDs, working directories, agent
kinds, session names, pane coordinates, sidebar choices and verification
metadata in
`${XDG_STATE_HOME:-$HOME/.local/state}/tmux-agent-monitor/resume.json`.
Keep this file private. The monitor requires a user-owned 0700 directory
and 0600 file. It saves no prompts, transcripts, pane titles, commands or
environment there. The CLI's process arguments expose the UUID. Other
tools, including tmux-resurrect, can independently save commands and
scrollback. To stop capture, set the option to `off` and reload. Run
`bin/agent-monitor resume clear` to erase the snapshot and live associations
even outside tmux or after disabling the monitor. This leaves CLI histories
and upstream backups untouched.

## Agent hooks

Use **one registration per event**. If your existing hook commands forward
to `bin/agent-monitor-hook`, skip the marketplace installation to avoid
duplicate reports and desktop alerts.

The hooks look for the first existing checkout directory in
`~/.tmux/plugins/tmux-agent-monitor` and
`${XDG_CONFIG_HOME:-$HOME/.config}/tmux/plugins/tmux-agent-monitor`.
For a different location, set the following in your login environment before
starting tmux and the agents.

```sh
export TMUX_AGENT_MONITOR_DIR="/absolute/path/to/tmux-agent-monitor"
```

Setting the variable disables fallback. An invalid path or missing entry point
silently skips the hook. The plugin runs code from the checkout on each event,
so changes to that code apply immediately. Cached plugins and commands using
`bin/agent-monitor-hook` still need a working `python3` on PATH to start the
compatibility shim. It forwards to the configured interpreter. Refresh the
plugins to use the configured interpreter directly.

### Install the hooks

Run the commands for each agent on every host where you run tmux. For a
GitHub marketplace, install directly from the published repository.

```sh
claude plugin marketplace add shivamshivanshu/tmux-agent-monitor
claude plugin install monitor-hooks@tmux-agent-monitor

codex plugin marketplace add shivamshivanshu/tmux-agent-monitor
codex plugin add monitor-hooks@tmux-agent-monitor
```

To use the **local TPM checkout** instead, replace
`shivamshivanshu/tmux-agent-monitor` in the two marketplace commands with
`"$HOME/.tmux/plugins/tmux-agent-monitor"` or your checkout path. Use one
marketplace source per agent. [Verify the hooks](#verify-the-hooks) after installation.

### Update the hooks

Update the [TPM plugin](INSTALL.md#quickstart) first and reload tmux.
The monitor code lives in the TPM checkout even when the hook definitions
come from GitHub. Check the source for each agent with
`claude plugin marketplace list` or `codex plugin marketplace list`.

**GitHub marketplace** • Refresh the marketplace and update the installed
plugin. These commands assume a user-scope Claude installation.

```sh
claude plugin marketplace update tmux-agent-monitor &&
  claude plugin update monitor-hooks@tmux-agent-monitor --scope user

codex plugin marketplace upgrade tmux-agent-monitor &&
  codex plugin add monitor-hooks@tmux-agent-monitor
```

**Local marketplace** • Update the directory you registered. If it is your
TPM checkout, the TPM update above already did this. Claude reads the files
on restart and can report “latest” even when the checkout is stale.
Codex caches a copy, so rerun `codex plugin add monitor-hooks@tmux-agent-monitor`
after updating the directory.

### Verify the hooks

Restart the agents after installation or an update. For version 1.1.0,
check **nine Claude hooks** with `claude plugin details monitor-hooks@tmux-agent-monitor`
and **seven Codex hooks** in `/hooks`. Review the Codex commands on each host
before granting trust. Both agents should list `Interrupt`. For manual
registrations, match the events and arguments in
[Claude's manifest](plugins/claude/hooks/hooks.json) and
[Codex's manifest](plugins/codex/hooks/hooks.json).

Submit a prompt and check that the agent shows RUN. Interrupt the active
turn and check for IDLE without an unread completion. For a pane stuck
at IDLE, [check the hook source](INSTALL.md#verify-the-installation).

### Hook events

| Hook | Effect |
|---|---|
| `SessionStart` | Capture for opt-in chat resume only |
| `UserPromptSubmit` | Open a turn and show RUN |
| `PostToolUse`, Claude `PostToolUseFailure` | Resume RUN within an open turn |
| Claude `PermissionRequest` for `AskUserQuestion` | WAIT for an answer at once, without a toast |
| Claude `Notification` with `permission_prompt` or `elicitation_dialog` | WAIT for permission or an answer, unless already waiting |
| Codex `PermissionRequest` | WAIT for approval unless launched with explicit automatic review |
| `Stop` | Return to IDLE, showing DONE for an unseen completion |
| `Interrupt` | Return to IDLE without DONE |
| `SessionEnd` | Release the matching session and clear its status |

A new prompt reopens a closed turn. The monitor rejects conflicting session
and turn IDs. Stop needs both IDs, except that Claude can omit the turn ID
in an open matching session. Such events are ordered by receipt. A repeated
Claude Stop without a turn ID can appear genuine after the next prompt in
the same session.

Claude sends its `Notification` about six seconds after a prompt appears, so
a permission prompt shows WAIT after that delay. Claude reports nothing when
you approve a tool. A late approval therefore keeps WAIT until the tool ends.
A background subagent that asks after the main turn has ended is not shown.

Claude's `Notification` and Codex's `PermissionRequest` send an OSC 9 toast by default.

Toasts go directly to the attached tmux client's terminal or to the controlling
terminal outside tmux. They include the working directory basename and message
when supplied. A detached session has no toast destination. Status reports store
only event metadata and hashed identities. [Chat resume](#resume-a-chat)
adds a separate private file. State and resume updates require a top-level
reporter that can be traced to the pane's live agent process.

To stop reporting, disable the hook plugin or remove your registrations and
restart the agents. Disable and reload the monitor to clear outstanding status. Disabling
the tmux monitor alone leaves hook ownership unchanged. If you handed off
alerts to the monitor, use `bin/agent-monitor alerts restore-hooks` to resume
hook notifications.

### Codex automatic review

Codex reports a permission request before deciding who reviews it. When you
launch with `codex --approve-for-me` or `codex -c 'approvals_reviewer="auto_review"'`,
the monitor ignores approval requests for that process. The pane stays RUN
and neither the hook nor the monitor sends an approval toast. Other events,
including `Interrupt`, still work. This only affects display and notifications.

The monitor checks launch arguments, never transcripts or screen contents.
If the launch is unreadable or automatic review comes only from configuration
or policy, requests still show WAIT and can notify. Codex may change reviewers
within a process, including when switching conversations. Restart with the
appropriate flags when changing modes or a real prompt could go unannounced.

## Agent feed v1

[The shared JSON contract](docs/agent-feed-v1.md) defines server snapshots and reference fixtures for any client. The publisher supports **WezTerm** with [Agent Desk](https://github.com/shivamshivanshu/wezterm-agent-desk). Other terminal integrations are **TBD**.

### Optional WezTerm feed

From the plugin directory inside tmux, run `bin/agent-monitor wezterm summary`
to send server-wide counts and ages to the current terminal. Use `detail`
to include up to 12 anonymous agent rows or `off` to stop. Detaching or
reloading the monitor clears the opt-in.

A separate WezTerm reader must consume the `TMUX_AGENT_DESK_V1` user variable
to display the feed. Publishing leaves unread agents unchanged and sends no
notifications by default. For requests that persist through a one-second grace period, see [optional alerts](docs/wezterm.md#optional-alerts). See the [transport, privacy and delivery limits](docs/wezterm.md).

## Diagnostics and limits

From the plugin directory, `bin/agent-monitor doctor` reports the selected
Python version and executable for this invocation and checks live bindings,
hooks, session monitor registrations and the last scan. Reload to repair
a missing watcher. If another command owns `@am_watch`, resolve the conflict
first. Reload and disable leave that command in place.

Run `bin/agent-monitor doctor --probe` to test the binary on PATH in a
disposable server without loading your config. It checks pane processes, split
geometry, focus, tmux hook delivery and whether the installed watcher triggers
a scan. On the polling backend it waits for a completed periodic scan.
The probe uses the selected Python for its own workers, even outside
tmux. It does not accept `-S`.

```sh
bin/agent-monitor list --json
bin/agent-monitor explain %1 --json
bin/agent-monitor scan
bin/agent-monitor -S /path/to/socket jump attention --client /dev/pts/3
```

Use `-S` before the command outside tmux. Without an explicit client, jumps
require a single interactive viewer of the invoking pane on the same server.
JSON v1 exposes stable IDs, alias indices, kind, phase, unread, timestamp and
rule provenance. It excludes labels, paths, prompts and titles. To see opt-in
aggregate counters use `tmux show-options -s | grep '^@am_'` locally. Avoid
sharing raw tmux options, which include configuration and encoded metadata.

One local worker per server handles scans and exits on disable or server
shutdown. A tmux timer restarts a lost worker. When tmux provides monitor
hooks and output generations, the monitor uses events and a 10-second
recovery pass. The fallback polls every two seconds. Run `scan` for immediate reconciliation and reload
if doctor shows a missing heartbeat. A scan verifies processes and applies
pending events. Only an explicit preview reads terminal contents, up to 64 KiB.
Missed hooks can leave stale status until another event arrives. On macOS the
monitor reads the arguments of possible agent processes to tell interactive
sessions from commands such as `codex exec`. It never stores or logs them.

Discovery checks for the exact process names `claude` and `codex` and their
supported script launchers. Hidden processes, renamed binaries, nested
terminals and opaque wrappers may prevent discovery. On macOS, a process
named like `2.1.354` also counts as Claude when the running executable matches
`~/.local/share/claude/versions/<version>` exactly. This works across upgrades
even if the launcher symlink has moved.

A stopped agent shows SUSPENDED. A temporary failure to verify a known
agent shows UNKNOWN. Both preserve the previous phase, its age, unread
status and pending events. When the same process returns, the monitor
restores its state or applies newer events. Exit and replacement discard the
old status and pending events. A reload keeps status, pending events and labels
for processes it can still verify, and hooks that fire meanwhile wait for it.
Run `bin/agent-monitor disable` before reloading to start from a clean state.

The selected pane of any interactive viewer clears unread outside
copy mode and this plugin's popups. With focus reporting enabled the client
must also be focused.
Only the opt-in resume file survives a server restart.

## Local verification

```sh
sh -n agent-monitor.tmux
python3 -m unittest discover -s tests -t .
```

Tests use disposable home directories, tmux sockets, simulated agents and
real terminal devices. The TPM test exercises the [Quickstart](INSTALL.md#quickstart) when
`~/.tmux/plugins/tpm` is installed. Set `AM_RESURRECT_PLUGIN` and
`AM_CONTINUUM_PLUGIN` to the respective checkout directories to run the real
save and restore tests.

CI uses the latest stable Python 3 and Homebrew tmux on Linux and macOS.
Both run the diagnostic probe. Linux runs the full suite, and macOS checks
process detection, TPM startup and navigation. To exercise the polling
fallback locally, put tmux 3.7b first on `PATH` before running the tests.

After changing hook delivery, run both burst tests separately. Each launches
eight simulated agents and checks that their pane marks settle after each
wave. The default gives each hook its own session. The second run keeps
hooks on their agent's terminal.

```sh
python3 -m tests.burst
python3 -m tests.burst --attached
```

For a live Codex check, compare a manual approval with the same request
under `--approve-for-me`. Only the manual request should show WAIT.
With [monitor alerts](docs/wezterm.md#optional-alerts) enabled, hold the
manual request past the one-second grace period and check for one toast.
Interrupt the turn and confirm IDLE, then submit a new prompt and confirm RUN.

The [manual resume test](tests/test_resume.py) can time out waiting four
seconds for the resumed command when ten copies run concurrently. The cause
is unknown. To reproduce the single-test baseline, run
`python3 -m unittest tests.test_resume.Manual.test_empty_live_picker_and_literal_cwd`.

See [benchmarks](docs/benchmarks.md) for the measurement procedure and
historical timings. The scanner uses procfs on Linux and `ps` and libproc
on macOS. Both burst modes passed on macOS with tmux 3.8a and Python 3.14.
SSH latency remains unmeasured.

## Python development checks

Run these from the repository root with Python 3.14 or newer.
The tools are only needed for development.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/ruff check .
.venv/bin/mypy
```

## License

[MIT](LICENSE)
