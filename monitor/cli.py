import argparse
import json
import sys
import time
from dataclasses import asdict

from .model import Absent, AlertAction, Evidence, FeedMode, Phase
from .tmux import Server, TmuxError


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="agent-monitor", suggest_on_error=True)
    parser.add_argument("-S", dest="socket")
    parser.add_argument("--server", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--epoch", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "disable", "worker"):
        commands.add_parser(name)
    commands.add_parser("doctor").add_argument("--probe", action="store_true")
    commands.add_parser("resume").add_argument("action", choices=["save", "clear"])
    panel = commands.add_parser("panel")
    panel.add_argument("session", type=int)
    panel.add_argument("nonce")
    feed = commands.add_parser("wezterm")
    feed.add_argument("mode", choices=[*FeedMode, "off"])
    feed.add_argument("--client")
    alerts = commands.add_parser("alerts")
    alerts.add_argument("action", choices=list(AlertAction))
    alerts.add_argument("--client")
    alerts.add_argument("--confirm-hooks", action="store_true",
                        help="only updated monitor hooks or no hooks send notifications")
    scan = commands.add_parser("scan")
    scan.add_argument("trigger", nargs="?", default="manual", help=argparse.SUPPRESS,
                      choices=["manual", "bootstrap", "periodic", "follow", "event"])
    scan.add_argument("ticket", nargs="?", default="", help=argparse.SUPPRESS)
    for name in ("list", "explain"):
        sub = commands.add_parser(name)
        if name == "explain":
            sub.add_argument("pane")
        sub.add_argument("--json", action="store_true")
    for name in ("jump", "picker", "peek", "back", "label", "toggle"):
        sub = commands.add_parser(name)
        if name == "jump":
            sub.add_argument("action", choices=["attention", "next", "previous"])
        if name == "picker":
            sub.add_argument("mode", choices=["side", "wide"])
        sub.add_argument("--client")
        sub.add_argument("--source", help=argparse.SUPPRESS)
    for command in commands.choices.values():
        command.suggest_on_error = True
    return parser.parse_args()


def report(server: Server, args: argparse.Namespace) -> None:
    from . import inventory
    if args.command == "explain":
        from . import codec, process, reduce
        from .report import pending
        ref = next((r for r in inventory.read(server) if r.pane == args.pane), None)
        if not ref:
            raise TmuxError("pane missing")
        owner = process.identify(ref, process.snapshot([ref]))
        prior = codec.decode(ref.record)
        hint = pending(ref.inbox, server.epoch, owner, prior) if not isinstance(owner, Absent) else None
        state = reduce.step(prior, owner, False, time.time(), hint)
        fresh = (Evidence(state.phase, state.rule, state.source) if state
                 else Evidence(Phase.UNKNOWN, "unavailable", "process"))
        result = dict(pane=ref.pane, evidence=getattr(owner, "provenance", None),
                      reason=getattr(owner, "reason", None), observation=asdict(fresh),
                      held=bool(state and state.held),
                      pending=hint is not None,
                      previous=prior.phase if prior else None, since=prior.since if prior else None,
                      rule=prior.rule if prior else None, source=prior.source if prior else None,
                      age=max(0, int(time.time() - prior.since)) if prior else None)
        print(json.dumps(result) if args.json else "\n".join(f"{k} {v}" for k, v in result.items()))
        return

    from .navigate import priority
    agents = []
    for row in sorted(inventory.rows(server), key=priority):
        ref, state = row.ref, row.state
        if not args.json:
            phase = "done" if state.mark == "D" else state.phase
            print(ref.aliases[0].target(ref.pane), state.kind, phase)
            continue
        agents.append(dict(pane=ref.pane, pane_index=ref.index, aliases=[asdict(a) for a in ref.aliases],
                           kind=state.kind, phase=state.phase, unread=state.unread, since=state.since,
                           source=state.source, rule=state.rule))
    if args.json:
        print(json.dumps(dict(version=1, agents=agents)))


def main() -> int:
    args = arguments()
    try:
        if args.command == "doctor" and args.probe:
            if args.socket:
                raise TmuxError("doctor --probe uses an isolated server, omit -S")
            from .probe import probe
            print(probe())
            return 0
        if args.command == "resume" and args.action == "clear":
            from .resume import clear
            clear()
            return 0
        server = Server.connect(args.socket)
        if args.server is not None and (server.pid != args.server or server.epoch != args.epoch):
            return 0
        if args.command in ("install", "disable", "doctor"):
            from . import install
            if args.command == "install":
                install.install(server)
            elif args.command == "disable":
                with server.writer():
                    install.clean(server, False)
            else:
                print(install.doctor(server))
        elif args.command == "alerts":
            from . import alerts
            print(alerts.configure(server, AlertAction(args.action), args.client, args.confirm_hooks))
        elif not server.epoch:
            raise TmuxError("run agent-monitor install first")
        elif args.command == "resume":
            from .resume import save
            print(f"Saved {save(server)} chats")
        elif args.command == "toggle":
            from . import navigate, sidebar
            sidebar.toggle(server, navigate.resolve(server, args.client, args.source))
        elif args.command == "panel":
            from .sidebar import run
            run(server, f"${args.session}", args.nonce)
        elif args.command == "worker":
            from .schedule import worker
            worker(server)
        elif args.command == "scan":
            from .schedule import fire
            fire(server, args.trigger, args.ticket)
        elif args.command == "wezterm":
            from . import wezterm
            print(wezterm.configure(server, "off" if args.mode == "off" else FeedMode(args.mode), args.client))
        elif args.command in ("list", "explain"):
            report(server, args)
        else:
            from .navigate import interactive
            interactive(server, args)
        return 0
    except (TmuxError, OSError, ImportError) as error:
        if args.server is None:
            print(f"agent-monitor: {error}", file=sys.stderr)
        return 1
