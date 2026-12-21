# tmux-agent-monitor

Find Claude Code and Codex panes across sessions on one tmux server. Press **prefix + B**
to see the agent list, or **prefix + A** to jump to the
next one that needs attention.

The monitor uses the same per-pane state for the picker and the colored
block beside each window name. If several agents share a window, the first
matching row below determines its color.

| Block | Picker | Meaning |
| --- | --- | --- |
| Red | WAIT | An agent needs input |
| Teal | DONE | A turn ended while you were away |
| Amber | RUN | An agent is working |
| None | IDLE, UNKNOWN, SUSPENDED | No active mark |

DONE tells you a turn ended. Check the agent's output for success or failure.

## Quickstart

With [TPM](https://github.com/tmux-plugins/tpm), put this before TPM starts
in your tmux configuration.

```tmux
# -----BEGIN----- tmux-agent-monitor
set -g @plugin 'shivamshivanshu/tmux-agent-monitor'
# set -g @agent-monitor-python '/absolute/path/to/python3.14'
set -g @agent-monitor-side-mode 'session'
set -g @agent-monitor-side-position 'right'
# Optional, requires the agent hooks
# set -g @agent-monitor-resume 'manual'
# -----END----- tmux-agent-monitor
```

Reload your configuration, press **prefix + I** to install, then **prefix + B**
to toggle the sidebar. Requires tmux 3.7+ and Python 3.14+ with curses.
If `python3` is older, set [`@agent-monitor-python`](INSTALL.md#choosing-python)
to the absolute interpreter path before reloading.

[Copy the full Quickstart configuration](INSTALL.md#quickstart) for panel
sizing, startup, key bindings, colors and tmux-resurrect. The monitor works
without agent hooks. Only the [optional hooks](#optional-agent-hooks) send
desktop notifications.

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

Set this before loading the monitor to make **prefix + B** toggle a tiled pane.
The default setting is `popup`.

```tmux
set -g @agent-monitor-side-mode session
```

With the default settings, each session starts with its sidebar off.
Opening it adds a 34-column pane on the right and leaves focus on your work. The pane follows the session's active
window. Use normal pane navigation to enter it. When multiple interactive
clients select the sidebar, it ignores typing until only one selects it.
Enter jumps to an agent without turning off the sidebar. A jump from the
sidebar uses the last live work pane in that window for Q when available,
preserving any existing return location. A jump to another session leaves
each session's own sidebar setting in effect.

Toggle it off from any pane with **prefix + B**, or press q or Escape at the
top of the list. Killing the pane also turns it off. Reloading in session mode
keeps the toggle. Switching back to `popup` or disabling the monitor clears it.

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

## Status and configuration

The status line shows server-wide counts for waiting (W), unseen completions
(D) and running (R) when space permits.

Set these global options before TPM starts and reload. With default sizing,
the window needs 115 columns for the sidebar, border and work panes.

| Option | Default | Values |
| --- | --- | --- |
| `@agent-monitor-side-mode` | `popup` | `popup` or `session` |
| `@agent-monitor-side-position` | `right` | `left` or `right` for either side view |
| `@agent-monitor-side-width` | `34` | 20–120 columns, session mode |
| `@agent-monitor-min-work-width` | `80` | 20–500 work columns, session mode |
| `@agent-monitor-side-start` | `off` | `on` opens the sidebar in sessions without a prior choice |
| `@agent-monitor-resurrect` | `off` | `on` hides the sidebar for supported saves |
| `@agent-monitor-resume` | `off` | `manual` or `auto` enables [exact chat resume](#resume-a-chat) |
| `@agent-monitor-style` | `auto` | `auto`, `strip` or `off` |
| `@agent-monitor-summary` | `on` | `off` hides server counts |
| `@agent-monitor-diagnostics` | `off` | `on` enables scan counters |

Set `@agent-monitor-key-<suffix>` to change a key, for example
`set -g @agent-monitor-key-side X`. Key suffixes are in the table. Choose A–Z except M, or `none`. Occupied keys
are skipped. Check `doctor` for conflicts. Style `auto` replaces the exact
legacy Gruvbox suffix, skips unfamiliar legacy references and otherwise
appends a strip. Style `strip` forces the strip. Style `off` disables both
decorations. Per-window overrides win. Custom formats can use
`#{?#{m:*W*,#{P:#{@am_mark}}},#[bg=#fb4934]  #[default],}` for a waiting strip.
The picker, strip and counts use the same per-pane state.

## Resume a chat

This is opt-in. Enable `@agent-monitor-resume manual` and install the
[agent hooks](#optional-agent-hooks). From the plugin directory inside tmux,
run `bin/agent-monitor resume save`. Press **prefix + G**, then **r**,
even if there are no live agents. Select a saved chat with j/k or arrows.
Escape returns to the live list. Enter opens a new window in your session
and runs `codex resume UUID` or `claude --resume UUID` in the saved directory.
The CLI decides whether the chat is still available. A stale selection,
missing executable, missing directory or CLI exit leaves a login shell.

There is one latest snapshot per user and state directory across servers.
A [protected save](INSTALL.md#saving-layouts) also replaces it, including
when it finds zero chats. Choose `auto` to resume in newly created panes on
a compatible protected restore and restore each session's sidebar choice
at the currently configured edge. A standalone save makes the snapshot
manual-only until the next protected save. Invalid modes act like `off`.

The monitor accepts standard UUIDs from top-level `SessionStart` and
`UserPromptSubmit` events after verifying the foreground agent. A matching
`SessionEnd` or missing or malformed ID clears the association. An event
missed entirely can leave the last ID stale. After changing chats or
reloading the monitor, submit a prompt in each wanted chat before saving.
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

## Optional agent hooks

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

For a fresh install, run the pair for each agent you use from this repo root.

```sh
claude plugin marketplace add "$PWD"
claude plugin install monitor-hooks@tmux-agent-monitor

codex plugin marketplace add "$PWD"
codex plugin add monitor-hooks@tmux-agent-monitor
```

Restart the agents. Check `claude plugin details monitor-hooks@tmux-agent-monitor`
and review and trust the Codex commands in `/hooks`. Recheck after plugin changes.
For an existing installation, refresh or reinstall the hook plugins from
the updated marketplace and restart both agents. Verify **six** hooks per
agent and recheck Codex trust. `SessionStart` is capture-only for resume.
`UserPromptSubmit` and `PostToolUse` signal work,
`Stop` can confirm completion and `SessionEnd` releases a matching session.
The attention hook sends one OSC 9 toast for Claude `Notification` of type
`permission_prompt` or `elicitation_dialog`, or Codex `PermissionRequest`.
Codex requests trigger a screen check because approval can be automatic.

Toasts go directly to the attached tmux client's terminal or to the controlling
terminal outside tmux. They include the working directory basename and message
when supplied. A detached session has no toast destination. Status reports store
only event metadata and hashed identities. [Chat resume](#resume-a-chat)
adds a separate private file. It ignores reports it
can't attribute to a live agent and continues sampling the screen.

To roll back to screen detection alone, disable the hook plugin or remove the
corresponding user registrations, restart the agents and verify their hooks.
Disable the old registration before switching between plugins. Disabling the
tmux monitor alone leaves the agent hooks and their toasts active.

## Optional WezTerm feed

From the plugin directory inside tmux, run `bin/agent-monitor wezterm summary`
to send server-wide counts and ages to the current terminal. Use `detail`
to include up to 12 anonymous agent rows or `off` to stop. Detaching or
reloading the monitor clears the opt-in.

A separate WezTerm reader must consume the `TMUX_AGENT_DESK_V1` user variable
to display the feed. Publishing leaves unread agents unchanged and sends no
notifications. See the [wire format, privacy and delivery limits](docs/wezterm.md).

## Diagnostics and limits

From the plugin directory, `bin/agent-monitor doctor` reports the selected
Python version and executable for this invocation and checks live bindings,
hooks, session monitor registrations and the last scan. Reload to repair
a missing watcher. If another command owns `@am_watch`, resolve the conflict
first. Reload and disable leave that command in place.

Run `bin/agent-monitor doctor --probe` to test the binary on PATH in a
disposable server without loading your config. It checks capture, split
geometry, focus, hook delivery and whether the installed watcher triggers
a scan. On the polling backend it waits for a completed periodic scan.
The probe uses the selected Python for its own workers. Outside tmux it
requires `python3` on PATH and does not accept `-S`.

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
if doctor shows a missing heartbeat. Sampling can miss short prompts, hidden
processes, renamed binaries, nested terminals and opaque wrappers. The monitor checks for the exact
process names `claude` and `codex` and their supported script launchers. Capture is bounded to 64 KiB, with no history
or persistent screen log. A changed UI can remain unknown. An uncertain frame
holds the old display for up to five seconds and breaks completion tracking.
Without hook evidence, two ready observations at least 500 ms apart confirm
completion. The selected pane of any interactive viewer clears unread outside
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

See [benchmarks](docs/benchmarks.md) for the measurement procedure, timings
and CPU overhead. The scanner uses procfs on Linux and system ps on macOS.
The macOS adapter and SSH latency have not been verified.
