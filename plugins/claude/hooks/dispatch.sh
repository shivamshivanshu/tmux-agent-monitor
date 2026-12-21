#!/bin/sh
if [ "${TMUX_AGENT_MONITOR_DIR+x}" ]; then
    root=$TMUX_AGENT_MONITOR_DIR
elif [ -d "$HOME/.tmux/plugins/tmux-agent-monitor" ]; then
    root=$HOME/.tmux/plugins/tmux-agent-monitor
else
    root=${XDG_CONFIG_HOME:-$HOME/.config}/tmux/plugins/tmux-agent-monitor
fi
case $root in
    /*) ;;
    *) exit 0 ;;
esac
hook=$root/bin/agent-monitor-hook
[ -f "$hook" ] && [ -r "$hook" ] || exit 0
exec python3 -IS "$hook" "$@"
