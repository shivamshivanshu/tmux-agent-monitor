# Install tmux-agent-monitor

Use tmux **3.7 or later** and Python **3.14 or later** with curses on the
machine running the tmux server. [TPM](https://github.com/tmux-plugins/tpm)
installs the public plugin for you. No fork or manual clone is required.

## Quickstart

Paste this block into `~/.tmux.conf` **before** the line that runs TPM.
The default panel opens on the right and follows your active window.
Set `@agent-monitor-side-position` to `left` to move it.

```tmux
# -----BEGIN----- tmux-agent-monitor
# If you use tmux-resurrect, declare it before the monitor.
# set -g @plugin 'tmux-plugins/tmux-resurrect'
# set -g @agent-monitor-resurrect 'on'

# Optional, stores private chat IDs and directories. Requires agent hooks.
# set -g @agent-monitor-resume 'manual'

set -g @plugin 'shivamshivanshu/tmux-agent-monitor'
# set -g @agent-monitor-python '/absolute/path/to/python3.14'
set -g @agent-monitor-side-position 'right'
set -g @agent-monitor-side-width '34'
set -g @agent-monitor-min-work-width '80'
set -g @agent-monitor-diagnostics 'off'

set -g @agent-monitor-key-picker 'G'
set -g @agent-monitor-key-attention 'A'
set -g @agent-monitor-key-next 'J'
set -g @agent-monitor-key-previous 'K'
set -g @agent-monitor-key-peek 'V'
set -g @agent-monitor-key-back 'Q'
set -g @agent-monitor-key-label 'N'
# -----END----- tmux-agent-monitor
```

1. Reload your configuration with `tmux source-file ~/.tmux.conf`. If you use
   `~/.config/tmux/tmux.conf`, edit and source that file instead.
2. Press your tmux prefix, then **Shift-I** to install with TPM. The default
   prefix is **Ctrl-B**. If you already installed the plugin, use **Shift-U**
   and select `tmux-agent-monitor` to update it. Reload the configuration
   after the update so the running server uses the new hooks and worker.
3. Press **prefix + B** to toggle the panel. Use **prefix + G** for the wide
   picker, including on small or zoomed windows. In either list, press
   **a** to show just waiting agents and unseen completions.

For mouse navigation, enable `set -g mouse on` in your tmux configuration.
Click a live agent to jump or scroll to move the highlight. Mouse support
depends on your terminal and Python curses build.

The panel opens automatically on attached, unzoomed windows with at least
115 columns. It stays hidden in linked windows and with synchronized panes.
Closing it with **prefix + B** persists across reloads. If your old config
sets `@agent-monitor-side-start off`, change it to `on` for automatic startup.
Set `@agent-monitor-side-mode popup` for a temporary picker instead.
See [controls and settings](README.md#controls) for details.

If you plan to move a checkout installed by an older version, update and
reload it once at the original path first. This records the installed
watcher command so the next reload can remove it after the move.

### Choosing Python

When upgrading, check that `python3` is Python 3.14+ with curses. If needed,
uncomment `@agent-monitor-python` above and set it to one executable name
(such as `python3.14`) or an absolute path. Paths can contain spaces. Flags,
relative paths and shell commands are unsupported. Each caller resolves
a name on its own PATH. Use an absolute path when tmux, agents and your
shell have different environments.

Each launch uses the target server's global setting, or `python3` when
the setting is empty or unset. A name like `python3.14` selects that exact
executable. If you remove it during an upgrade, update the setting too.
Hooks silently skip events when the interpreter is unavailable.

On install or reload, the monitor reports an outdated Python version before
changing the server. If curses cannot load, tracking and keyboard navigation
still work. The sidebar, picker, peek and label editor stay disabled.
Run `bin/agent-monitor doctor` inside tmux to check the interpreter and
warnings. To return to `python3`, remove the option from your config, run
`tmux set -gu @agent-monitor-python` and reload the config.

Outside tmux, use `bin/agent-monitor -S /path/to/socket doctor` to select
a server. Without a target, hooks and `doctor --probe` use `python3` on PATH.

### Saving layouts

If you use tmux-resurrect, uncomment the two tmux-resurrect lines. Keep only one
declaration of tmux-resurrect, above the monitor. Leave your existing
Continuum and pane capture preferences in place.

With `@agent-monitor-resurrect on`, the monitor briefly hides its sidebar
during Continuum saves and the standard **prefix + Ctrl-S** save. This keeps
the panel out of the layout and scrollback archive on either side. Work
panes stay open. A redraw during saving is expected. If the sidebar had
focus, keystrokes can reach the temporary work pane until the panel returns.
A save that overlaps another save is skipped. The wrapper stops a stalled
save after 90 seconds and restores the panel when the window is eligible.

Check that both commands below point to `agent-monitor-resurrect`.

```sh
tmux show -gv @resurrect-save-script-path
tmux list-keys -T prefix | grep -E '[[:space:]]C-s[[:space:]]'
```

Custom bindings stay in place. Running the original save script directly
bypasses the monitor. Close the sidebar before using an unprotected save path.

### Resuming saved chats

Install or refresh the [Claude Code and Codex hooks](README.md#optional-agent-hooks)
and check all six registrations and Codex trust. Use the same
`XDG_STATE_HOME` or home directory in tmux, the hooks and your shell.
Uncomment the resume option and reload. With `manual`, run
`bin/agent-monitor resume save` from the plugin directory and use
**prefix + G**, **r** to [open a saved chat](README.md#resume-a-chat).
Standalone save and the picker work without tmux-resurrect.

For automatic resume, enable both tmux-resurrect lines, change `manual`
to `auto` and reload. Save via **prefix + Ctrl-S** or Continuum. Restore
via the stock **prefix + Ctrl-R** or Continuum. The monitor wraps each
stock path independently and leaves custom keys untouched. Check
`bin/agent-monitor doctor` and `tmux show -gv @resurrect-restore-script-path`.
The latter should end in `agent-monitor-restore`.

Automatic restore checks the tmux-resurrect scripts against revision
`cff343c`. Changed scripts, custom restore hooks, a nonempty
`default-command`, a mismatched `last` file or an unsafe layout can leave
you with ordinary tmux-resurrect behavior. Use simple absolute paths
without spaces for the plugins and resurrect directory, a socket without
commas and session names containing letters, digits, underscores or
internal hyphens. Paths containing `#` or backslashes require manual resume.
Automatic launch runs at most once per snapshot while the monitor stays
installed on a server. Reloading retains this guard. Explicitly disabling
the monitor removes it.
A change in the resurrect directory after saving can invalidate automatic
launch even when the layout looks identical. In either case, use the
manual picker or make a fresh protected save.

Keep `codex` and `claude` on the tmux server's PATH. If the list is empty,
check hooks, state directory permissions and mode, submit a prompt in a
foreground agent and save again.

**Upstream overwrite warning.** tmux-resurrect can replace a sole pane,
even on repeated restore. The monitor skips automatic chat launch for an
occupied or already resumed pane. Use `set -g @resurrect-never-overwrite on`
to retain the original pane. New sessions inherit the saved sidebar
choice, including off, subject to the usual attachment, zoom and size
limits. Existing sessions keep their choice unless fully replaced.

### Verify the installation

Run inside tmux. Adjust the plugin directory if you use a custom TPM path.

```sh
cd "${TMUX_PLUGIN_MANAGER_PATH:-$HOME/.tmux/plugins}/tmux-agent-monitor"
bin/agent-monitor doctor
bin/agent-monitor list
```

`doctor` checks the running server. To test the tmux binary on your PATH
before an upgrade, use `bin/agent-monitor doctor --probe`. It starts and
removes a separate server. See [diagnostics](README.md#diagnostics-and-limits).

Screen detection works immediately. For desktop alerts and agent events,
follow the [optional Claude Code and Codex hook setup](README.md#optional-agent-hooks).

### Optional WezTerm publisher

From the plugin directory, run `bin/agent-monitor wezterm summary` in the
intended client. Use `detail` instead of `summary` only if you also want
individual agent states sent to that terminal. Run `bin/agent-monitor wezterm off`
to stop. Each new attachment starts off, and reloading the monitor clears
the opt-in. Run the command again after either event. Displaying the feed
requires a separate WezTerm reader. See the [protocol and client selection
guide](docs/wezterm.md) if several clients can see the same pane.

### Uninstall

To erase the private resume file's contents, run
`bin/agent-monitor resume clear` before uninstalling.
Remove the block from your tmux configuration. From the plugin directory,
run `bin/agent-monitor disable` inside the target server before removing the
plugin through TPM. Disable any agent hooks separately. Your sessions and
agent processes keep running.
