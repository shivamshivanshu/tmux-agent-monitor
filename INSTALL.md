# Install tmux-agent-monitor

Use tmux **3.7 or later** and Python **3.14 or later** with curses on the
machine running the tmux server. [TPM](https://github.com/tmux-plugins/tpm)
installs the public plugin for you. No fork or manual clone is required.

**Install the Claude Code and Codex plugins too.** TPM installs the monitor
that discovers agent processes. For RUN, WAIT, DONE and desktop alerts,
install `monitor-hooks` separately in each CLI you use, on every host
running those agents. Without the hooks, newly detected agents stay IDLE.

## Quickstart

[Choose a Python interpreter](#choosing-python) before starting tmux if
`python3` is too old or lacks curses.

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
3. Install the hook plugins below on each host. For an existing installation,
   [update the hooks](README.md#update-the-hooks) instead. Choose one
   marketplace source per agent to avoid duplicate notifications.

   ```sh
   # Claude Code
   claude plugin marketplace add shivamshivanshu/tmux-agent-monitor
   claude plugin install monitor-hooks@tmux-agent-monitor

   # Codex
   codex plugin marketplace add shivamshivanshu/tmux-agent-monitor
   codex plugin add monitor-hooks@tmux-agent-monitor
   ```

   To [use the local TPM checkout](README.md#install-the-hooks), replace the
   GitHub repository in each marketplace command with the checkout path.
   Restart both agents. Check `claude plugin details monitor-hooks@tmux-agent-monitor`
   for nine Claude hooks. Review and trust the seven Codex hooks in `/hooks`.
   Both plugins include `Interrupt` in version 1.1.0.
4. Press **prefix + B** to toggle the panel. Use **prefix + G** for the wide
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

Each launcher uses `TMUX_AGENT_MONITOR_PYTHON` from its own environment,
including hooks and commands outside tmux. An unset or empty value selects
`python3`. The old `@agent-monitor-python` option is ignored. Remove it
from your tmux configuration.

To override the default, add an export to your shell startup file before
starting tmux and your agents. For example, if `python3.14` is on PATH, use

```sh
export TMUX_AGENT_MONITOR_PYTHON=python3.14
```

Use one literal executable name or an absolute path. Paths can contain
spaces. Flags, relative paths and shell commands are unsupported. Each
caller resolves a name on its own PATH, so prefer an absolute path if
tmux and your agents have different environments.

For a running server, run the export in your shell, then update tmux
before reloading your configuration.

```sh
tmux set-environment -g TMUX_AGENT_MONITOR_PYTHON "$TMUX_AGENT_MONITOR_PYTHON"
```

To return to `python3`, remove the export, run `unset TMUX_AGENT_MONITOR_PYTHON`
and `tmux set-environment -gu TMUX_AGENT_MONITOR_PYTHON`, then reload.
In either case, update existing shells and restart agents from a refreshed
shell. Hooks silently skip events when the interpreter is unavailable.

On install or reload, the monitor reports an outdated Python version before
changing the server. If curses cannot load, tracking and keyboard navigation
still work. The sidebar, picker, peek and label editor stay disabled.
Run `bin/agent-monitor doctor` inside tmux to check the interpreter and
warnings. Outside tmux, use `bin/agent-monitor -S /path/to/socket doctor`
to select a server. The socket only determines which server to check.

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

Install or refresh the [Claude Code and Codex hooks](README.md#agent-hooks)
and verify the registrations and Codex trust. Use the same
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

Submit a prompt to a running agent. Use `bin/agent-monitor explain %1 --json`
with the agent's pane ID to check process and hook evidence. If it still
shows `no-hook`, check plugin registration, Codex trust and the checkout path.

### Optional WezTerm publisher

The publisher supports **WezTerm** with
[Agent Desk](https://github.com/shivamshivanshu/wezterm-agent-desk).
Other terminal integrations are **TBD**. Install Agent Desk on the machine
running WezTerm. The tmux sidebar and picker work without the publisher.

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
