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
launcher=$root/bin/agent-monitor
[ -f "$launcher" ] && [ -x "$launcher" ] || exit 0
exec "$launcher" --am-hook "$@"
