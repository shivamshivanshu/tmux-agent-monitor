"""Manual load test. Every agent's hooks fire together, then all pane marks must converge."""

import argparse
import json
import sys
import time
from pathlib import Path

from monitor import inventory
from monitor.model import Kind
from monitor.tmux import Server
from tests.support import ROOT, eventually
from tests.test_report import Delivery

WAVES = (("W", ("UserPromptSubmit", "wait")), ("R", ("PostToolUse",)), ("D", ("wait", "PostToolUse", "Stop")))


def wait_event(hooks: dict) -> tuple[str, dict[str, str]]:
    if "PermissionRequest" in hooks:
        return "PermissionRequest", {"tool_name": "AskUserQuestion"}
    return "Notification", {"notification_type": "permission_prompt"}


def calls(kind: Kind, pane: str, turn: int, events: tuple[str, ...]) -> list[tuple[str, str]]:
    hooks = json.loads((ROOT / "plugins" / kind / "hooks/hooks.json").read_text())["hooks"]
    result = []
    for event in events:
        name, fields = wait_event(hooks) if event == "wait" else (event, {})
        payload = dict(fields, hook_event_name=name, session_id="test-" + pane, turn_id=str(turn))
        result.append((hooks[name][0]["hooks"][0]["command"], json.dumps(payload)))
    return result


def script(kind: Kind, gate: Path, commands: list[tuple[str, str]], detached: bool) -> str:
    env = {"CLAUDE_PLUGIN_ROOT": str(ROOT / "plugins" / kind), "TMUX_AGENT_MONITOR_DIR": str(ROOT),
           "TMUX_AGENT_MONITOR_PYTHON": sys.executable}
    return f"""import os, subprocess, time
from pathlib import Path
while not Path({str(gate)!r}).exists():
    time.sleep(.01)
for command, payload in {commands!r}:
    subprocess.run(["sh", "-c", command], env=dict(os.environ, **{env!r}), input=payload, text=True,
                   check=True, timeout=6, start_new_session={detached})
"""


def run(agents: int, detached: bool, pause: float) -> int:
    case = Delivery("test_installed_dispatch_with_and_without_tty_and_nested_metadata")
    case.setUp()
    scratch = case.s
    try:
        panes = {f"%{index}": list(Kind)[index % len(Kind)] for index in range(agents)}
        for pane, kind in panes.items():
            if pane != "%0":
                scratch.run("new-window", "-d", "sleep 300")
            case.agent(kind, pane)
        scratch.run("set", "-g", "@agent-monitor-side-start", "off")
        scratch.cli("install")
        scratch.wait_for_bootstrap()
        server = Server.connect(scratch.socket)

        def marks() -> dict[str, str]:
            return {row.ref.pane: row.state.mark for row in inventory.rows(server)}

        mismatched = 0
        for turn in range(1, 4):
            for mark, events in WAVES:
                gate = scratch.home / f"go-{turn}-{mark}"
                done = []
                for pane, kind in panes.items():
                    burst = scratch.home / f"burst-{pane}.py"
                    burst.write_text(script(kind, gate, calls(kind, pane, turn, events), detached))
                    done.append(scratch.dispatch(pane, f"exec(open({burst.name!r}).read())"))
                gate.touch()
                eventually(lambda: all(path.exists() for path in done), timeout=25)
                start = time.monotonic()
                try:
                    eventually(lambda: marks() == dict.fromkeys(panes, mark), timeout=5)
                    print(f"turn {turn} {mark} settled in {time.monotonic() - start:.2f}s", flush=True)
                except AssertionError:
                    mismatched += 1
                    print(f"turn {turn} {mark} MISMATCH {marks()}", flush=True)
                if mark == "W":
                    time.sleep(pause)
        print(f"{mismatched} of 9 waves mismatched")
        return mismatched
    finally:
        case.doCleanups()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agents", type=int, default=8)
    parser.add_argument("--attached", action="store_true", help="keep each hook on its agent's terminal")
    parser.add_argument("--pause", type=float, default=0, help="seconds to hold after each WAIT wave")
    args = parser.parse_args()
    sys.exit(bool(run(args.agents, not args.attached, args.pause)))


if __name__ == "__main__":
    main()
