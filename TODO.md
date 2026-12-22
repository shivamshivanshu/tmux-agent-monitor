# Follow-up

- Preserve argument boundaries on macOS when deciding whether an agent is
  interactive. `ps` flattens arguments, so a quoted initial prompt containing
  `--help` (Codex) or `-p` (Claude) can hide a real agent. Cover both prompts
  and actual headless invocations. Keep prompt text out of logs and tmux state.
