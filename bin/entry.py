import os
import sys
from pathlib import Path


def login_shell() -> None:
    shell = os.environ.get("SHELL", "")
    if os.path.isabs(shell):
        try:
            os.execl(shell, "-" + os.path.basename(shell))
        except OSError:
            pass
    os.execl("/bin/sh", "-sh")


mode = sys.argv.pop(1)
if sys.version_info < (3, 14):
    if mode == "hook":
        sys.exit(0)
    print("agent-monitor needs Python 3.14+ with curses. Export TMUX_AGENT_MONITOR_PYTHON", file=sys.stderr)
    if mode == "launch":
        login_shell()
    sys.exit(1)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if mode == "cli":
    from monitor import cli

    sys.exit(cli.main())
elif mode == "launch":
    from monitor import resume

    resume.main(sys.argv[1:])
    login_shell()
elif mode == "restore":
    from monitor import restore

    sys.exit(restore.main(sys.argv[1:]))
elif mode == "resurrect":
    from monitor import resurrect

    sys.exit(resurrect.main(sys.argv[1:]))
elif mode == "hook":
    from monitor import notify

    # Only the notification handler may write to the hook caller.
    os.dup2(3, 1)
    os.close(3)
    notify.main()
