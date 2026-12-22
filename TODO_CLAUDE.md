# tmux-agent-monitor + WezTerm: Claude stress test, open bugs

Tested 2026-12-22, monitor `65953bb`, Agent Desk `3b8dfdf`, Claude Code 2.1.354, tmux 3.8a, macOS.
Launchers: `claude` and a wrapper that `exec`s it. No difference between them in any scenario run on both.
No code was changed for these bugs.

"Truth" is `status` in `~/.claude/sessions/<pid>.json`. It is undocumented, so use it to check, not as a contract.

## Setup for every repro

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

## 1. Esc or "No" leaves Claude stuck on working / waiting (high)

| Action | Truth | Monitor |
|---|---|---|
| Esc while streaming | idle | `working` for the 24s watched |
| Esc on a permission prompt | idle | `waiting/permission` for the 14s watched |
| Esc on AskUserQuestion | idle | `waiting/permission` for the 14s watched |
| Answer "No" on a permission prompt | idle | `waiting/permission` for the 26s watched |

It clears only on the next event: a new prompt, `/exit` or a reload. WezTerm gets the same wrong state
through the feed, so a dismissed prompt keeps showing WAIT.

**Repro**
1. Send `Write a 900 word essay about tea`, press Esc after about 4s. The monitor stays on `working`.
2. Send `Use Bash to run exactly: touch /private/tmp/x`, wait for `waiting`, then press Esc (or `4` for No).
   The monitor stays on `waiting`.

**Cause.** Claude fires neither `Stop` nor `PostToolUse` here. It does fire `Interrupt`: seen in all four cases
with a logging hook. The monitor accepts `Interrupt` for Codex only:
- `plugins/claude/hooks/hooks.json`: no `Interrupt` entry
- `monitor/notify.py:67`, `monitor/report.py:82`, `monitor/codec.py:99`: reject it when the kind is not Codex

**Potential fix.** Register `Interrupt` for Claude and drop the three Codex-only guards. `closes_turn` already
covers it, and only `Stop` sets unread, so an interrupt would go to idle without a false "done". Bump the Claude
plugin version, then refresh the plugin and restart Claude, since hooks are read from the installed plugin.

## 2. Waiting shows up about 7.5s late (medium)

Truth goes to `waiting` at once. The monitor stays on `working` for another 7.3 to 7.7s (4 of 4 runs).

**Repro.** Any permission prompt or AskUserQuestion in default permission mode. Compare the two outputs.

**Cause.** The hook listens for `Notification` (`permission_prompt`), which Claude sent 6.0s after
`PermissionRequest` in all three logged runs. Scan and sampling delay is the rest.

**Potential fix.** Use `PermissionRequest` as Claude's attention event for state. In auto mode it did not fire
for a command that was allowed automatically (1 run), so false waits look unlikely, but test a few more tools.
Decide separately whether the toast should stay on `Notification`: the 6s delay avoids a toast for a prompt
answered straight away. Fix bug 1 first, or every Esc'd prompt gets stuck sooner.

## 3. Questions are reported as permission (low)

AskUserQuestion shows `waiting/permission`, never `question`. The feed carries `reason: permission`, and the toast
says "Claude needs approval" instead of "needs input".

**Repro.** Send `Use the AskUserQuestion tool to ask me: red or blue?` and wait about 8s.

**Cause.** Claude sends `notification_type: permission_prompt` for questions too.

**Potential fix.** Comes with bug 2: `PermissionRequest` carries `tool_name`, so map `AskUserQuestion` to
`question` and everything else to `permission`.

## 4. Reload forgets live agent state (medium)

After `agent-monitor install` (what a tmux reload runs), every agent became `idle/no-hook` and two unread "done"
marks were lost.

**Repro.** Let an agent finish in a window you are not viewing so it shows `done`, then run
`$AM -S "$SOCK" install` and `list`.

**Cause.** Reload clears the pane records. The old screen rules could rebuild the state; hooks alone cannot until
the next event. From reading the code, not tested: an agent that is really waiting would show `idle` after a
reload until it is answered.

**Potential fix.** Keep a record across reload when its fingerprint still matches the live process. Or show
`unknown` instead of `idle` until the first hook arrives, which is at least honest.

## 5. Codex shows waiting while it is working (needs its own repro)

Seen on a live pane (`waiting/approval`, age 28s) while its screen said `Working (10m 01s)`. Not part of
the Claude test.

**Likely cause, not confirmed.** Codex was running with `--approve-for-me`. It would fire `PermissionRequest`, the
approval is automatic, and nothing clears the wait until `PostToolUse`, so a long command looks like a wait.

**Repro to try.** With `codex --approve-for-me`, ask for a command that needs approval and runs for 30s or more. Watch `list`.

**Potential fix.** Do not treat Codex `PermissionRequest` as waiting straight away when approvals are automatic,
or find an event that marks the approval as granted.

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
- Sandboxed Claude, plan approval, MCP elicitation, API errors (`StopFailure`), `/compact`.
