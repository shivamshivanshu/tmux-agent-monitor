# Sourced by bash -c with upstream restore.sh as $0.
am_check=$2 am_socket=$3 am_launch=$4 am_generation=$5 am_token=$6 am_layout=$7
shift 7
am_rows=("$@")
set --

tmux() {
    if [[ ${FUNCNAME[1]} == restore_pane_process && $1 == send-keys && $2 == -t ]]; then
        local start
        start=$(command tmux display -pt "$3" '#{pane_start_command}') || return 1
        [[ $start != *" $am_token"* ]] || return 0
    fi
    if [[ ${FUNCNAME[2]} == restore_pane && -n $pane_id ]]; then
        local row target index cwd
        for row in "${am_rows[@]}"; do
            IFS=$'\t' read -r target index cwd <<< "$row"
            [[ $pane_id == "$target" && $dir == "$cwd" ]] || continue
            local window=${target%.*}
            local -a expected
            case "${FUNCNAME[1]}:$1" in
                new_session:-S) expected=(-S "$am_socket" new-session -d -s "$session_name" -c "$dir") ;;
                new_window:new-window) expected=(new-window -d -t "$window" -c "$dir") ;;
                new_pane:split-window) expected=(split-window -t "$window" -c "$dir") ;;
                *) break ;;
            esac
            local -a actual=("$@")
            local i
            for ((i=0; i<${#expected[@]}; i++)); do
                [[ ${expected[i]} == "${actual[i]}" ]] || break 2
            done
            local prefix="cat '$_RESURRECT_DIR/restore/pane_contents//pane-$target'; exec "
            if (( $# == i+1 )) && [[ ${actual[i]} == "$prefix$TMUX_DEFAULT_COMMAND" ]]; then
                :
            elif (( $# == i )); then
                prefix=""
            else
                break
            fi
            AM_FOLDER=$_RESURRECT_DIR AM_LAYOUT=$am_layout "$am_check" --check || break
            if [[ -n $prefix ]]; then
                command tmux "${expected[@]}" "$prefix$am_launch $am_generation $index $am_token"
            else
                command tmux "${expected[@]}" "$am_launch" "$am_generation" "$index" "$am_token"
            fi
            return $?
        done
    fi
    command tmux "$@"
}

source "$0"
