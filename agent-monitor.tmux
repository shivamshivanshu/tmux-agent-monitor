#!/bin/sh
if ! command -v python3 >/dev/null 2>&1; then
    tmux display-message 'agent-monitor needs Python 3.9+ on PATH'
    exit 1
fi
exec "$(dirname "$0")/bin/agent-monitor" install
