# Install tmux-agent-monitor

Use tmux **3.7 or later** and Python **3.9 or later** with curses on the
machine running the tmux server. [TPM](https://github.com/tmux-plugins/tpm)
installs the public plugin for you. No fork or manual clone is required.

## Quickstart

Paste this block into `~/.tmux.conf` **before** the line that runs TPM.
It sets up a right sidebar that follows your active window. For a popup
instead, change `session` to `popup`. Both support `left` and `right`.

```tmux
# -----BEGIN----- tmux-agent-monitor
# If you use tmux-resurrect, declare it before the monitor.
# set -g @plugin 'tmux-plugins/tmux-resurrect'
# set -g @agent-monitor-resurrect 'on'

set -g @plugin 'shivamshivanshu/tmux-agent-monitor'
set -g @agent-monitor-side-mode 'session'
set -g @agent-monitor-side-position 'right'
set -g @agent-monitor-side-width '34'
set -g @agent-monitor-min-work-width '80'
set -g @agent-monitor-side-start 'off'
set -g @agent-monitor-style 'auto'
set -g @agent-monitor-summary 'on'
set -g @agent-monitor-diagnostics 'off'

set -g @agent-monitor-key-side 'B'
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
   and select `tmux-agent-monitor` to update it.
3. Press **prefix + B** to toggle the panel. Use **prefix + G** for the wide
   picker, including on small or zoomed windows. In either list, press
   **a** to show just waiting agents and unseen completions.

The plugin defaults to a popup when you omit the side mode. For a session
split, set `@agent-monitor-side-start` to `on` to open it automatically.
The default sizes require 115 columns, including one column for the border.
See [controls and settings](README.md#controls) for details.

### Saving layouts

If you use tmux-resurrect, uncomment the two optional lines. Keep only one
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

### Uninstall

Remove the block from your tmux configuration. From the plugin directory,
run `bin/agent-monitor disable` inside the target server before removing the
plugin through TPM. Disable any agent hooks separately. Your sessions and
agent processes keep running.
