# Claude: known limits and test notes

Stress tested on 2026-12-22 with Claude Code 2.1.354, tmux 3.8a and macOS.
The bugs found then are fixed. The Codex report moved to [TODO.md](TODO.md).

## Known limits

- **A permission prompt shows WAIT about six seconds late, by choice.** Claude also sends `PermissionRequest`
  at once, but it sends nothing when you approve. An early WAIT would last for the whole approved command.
  If Claude adds an approval event, map both events in
  [monitor/agents/claude.py](monitor/agents/claude.py).
- **A late approval keeps WAIT until the tool ends**, for the same reason.
- **A background subagent that asks after the main turn has ended is not shown.**
- **Claude sends no turn ID the monitor uses.** Its payloads carry `prompt_id`, which could tell turns apart.

"Truth" is `status` in `~/.claude/sessions/<pid>.json`. It is undocumented, so use it to check, not as a contract.

## Setup for a repro

```sh
AM=~/.tmux/plugins/tmux-agent-monitor/bin/agent-monitor
tmux -L cstress -f /dev/null new-session -d -s v
SOCK=$(tmux -L cstress display -p '#{socket_path}')
$AM -S "$SOCK" install
wezterm cli spawn --window-id 0 -- /opt/homebrew/bin/tmux -L cstress attach -t v
# in a pane of that server:
claude --model haiku --permission-mode default
# watch from anywhere:
while :; do $AM -S "$SOCK" list; cat ~/.claude/sessions/<pid>.json | grep -o '"status":"[a-z]*"'; sleep 1; done
# clean up:
tmux -L cstress kill-server
```

## Working correctly

- Both launchers detected. Prompt, tool, stop, unread, and unread clearing when viewed.
- Approving a permission, answering a question, `/clear`, `/exit`, Ctrl-Z and `fg`, `kill -9`, `--continue`.
- Background Bash and a subagent. With a background shell still running, the pane shows `done`; truth is `shell`.
- WezTerm tab subscribed by itself on attach, dropped on detach, subscribed again on reattach.
- All 46 round-one feed frames decoded by Agent Desk's own Lua, none rejected. Its test suite passes.
- Alert toasts reached the chosen client. `jump attention` went to a waiting agent. Sidebar toggle closed the panel.

## Not tested

- What WezTerm draws (tab marker, right status, inbox): no Screen Recording permission for a screenshot.
- Agent Desk's launcher and shortcuts, the monitor's picker, ssh or mosh, Linux.
- Plan approval, MCP elicitation, API errors (`StopFailure`), `/compact`.
