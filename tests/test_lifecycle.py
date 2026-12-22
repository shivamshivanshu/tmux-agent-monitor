import subprocess
from unittest.mock import patch

from monitor import install, resurrect
from monitor.model import Event
from monitor.schedule import arm
from monitor.tmux import Server, TmuxError
from tests.support import CLI, ROOT, TmuxTest, eventually


class LifecycleTest(TmuxTest):
    def test_repeated_install_cleanup_and_user_edits(self) -> None:
        self.s.run("bind", "G", "display", "mine", ";", "set-hook", "-g",
                   "session-created[7941]", "display mine")
        before = self.s.run("show", "-gv", "status-right")
        for _ in range(3):
            self.s.cli("install")
        self.assertIn("skipped key for picker", self.s.cli("doctor"))
        self.assertIn("mine", self.s.run("list-keys", "-T", "prefix"))
        self.assertEqual(self.s.run("show", "-gv", "status-right"), before)
        self.s.run("bind", "B", "display", "changed")
        self.s.run("set", "-gw", "window-status-format", "manual")
        self.s.cli("disable")
        self.s.cli("disable")
        self.assertEqual(before, self.s.run("show", "-gv", "status-right"))
        self.assertIn("changed", self.s.run("list-keys", "-T", "prefix"))
        self.assertIn("mine", self.s.run("show-hooks", "-g"))
        self.assertEqual("manual", self.s.run("show", "-gwv", "window-status-format"))
        for cmd in (("show", "-s"), ("show", "-p"), ("show",), ("show-hooks", "-g"),
                    ("show-hooks", "-gw"), ("list-keys",)):
            self.assertNotIn("@am_", self.s.run(*cmd))

    def test_disable_on_empty_persistent_server(self) -> None:
        self.s.run("set", "-s", "exit-empty", "off", ";", "set", "-g", "@agent-monitor-side-mode", "session")
        self.s.cli("install")
        eventually(lambda: self.s.run("show", "-sqv", "@am_last_scan"))
        self.s.run("kill-session")
        self.s.cli("disable")
        self.assertNotIn("@am_", self.s.run("show", "-s"))
        self.assertNotIn("am-", self.s.run("show-hooks", "-g"))

    def test_epoch_and_two_sockets(self) -> None:
        self.s.agent("codex", "fixture")
        self.s.run("run-shell", str(ROOT / "agent-monitor.tmux"))
        old = Server.connect(self.s.socket)
        self.s.cli("install")
        self.s.enqueue(Event.PROMPT, wake=True)
        old.publish("set -s @am_old_epoch 1")
        with self.assertRaises(TmuxError), old.writer():
            self.fail()
        self.assertEqual(self.s.run("show", "-sqv", "@am_old_epoch"), "")
        bad = subprocess.run([str(CLI), "list"], env=dict(self.s.env, TMUX=self.s.socket + ",1,0"),
                             capture_output=True, timeout=3)
        self.assertNotEqual(bad.returncode, 0)
        eventually(lambda: self.s.run("display", "-p", "#{@am_mark}") == "R")

    def test_poll_chain_and_old_tickets(self) -> None:
        self.s.cli("install")
        self.s.wait_for_bootstrap()
        server = Server.connect(self.s.socket)
        with server.writer():
            with patch.object(Server, "publish") as publish:
                arm(server, "periodic", 1)
            *options, timer = publish.call_args.args
            server.publish("set -su @am_queued", *options, timer.removesuffix(" }") + " ; set -s @stale_fired 1 }")
            old = server.call("show", "-sv", "@am_periodic")
            arm(server, "periodic", 3)
            current = server.call("show", "-sv", "@am_periodic")
            self.assertNotEqual(old, current)
            eventually(lambda: server.call("show", "-sqv", "@stale_fired"))
            self.assertEqual(server.call("show", "-sqv", "@am_queued"), "")
            self.assertEqual(server.call("show", "-sv", "@am_periodic"), current)
            eventually(lambda: server.call("show", "-sqv", "@am_queued") == "periodic")
        eventually(lambda: server.call("show", "-sv", "@am_periodic") != current)

    def test_scan_rejects_extra_arguments(self) -> None:
        for args in (("manual",), ("event",), ("periodic", "ticket")):
            with self.subTest(args=args):
                result = subprocess.run([str(CLI), "-S", self.s.socket, "scan", *args], env=self.s.env,
                                        capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 2)

    def test_stale_timer_and_lost_follow(self) -> None:
        self.s.cli("install")
        old = Server.connect(self.s.socket)
        self.s.cli("install")
        eventually(lambda: self.s.run("show", "-sqv", "@am_last_scan"))
        current = self.s.run("show", "-sv", "@am_periodic")
        arm(old, "periodic", 99)
        self.assertEqual(current, self.s.run("show", "-sv", "@am_periodic"))
        self.s.run("set", "-s", "@am_periodic", "0_lost", ";",
                   "set", "-s", "@am_follow", "0_lost")
        self.s.cli("scan")
        recovered = self.s.run("show", "-sv", "@am_periodic")
        self.assertNotEqual(recovered, "0_lost")
        self.assertNotEqual(self.s.run("show", "-sqv", "@am_follow"), "0_lost")
        self.s.cli("scan")
        self.assertEqual(recovered, self.s.run("show", "-sv", "@am_periodic"))

    def test_invalid_installation_preserves_bindings_hooks_and_epoch(self) -> None:
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        original = install.manifest(server)
        commands = [("show", "-sv", "@am_epoch"), ("list-keys", "-T", "prefix"),
                    ("show-hooks", "-g"), ("show-hooks", "-gw"), ("show", "-gv", "status-right")]
        before = [self.s.run(*args) for args in commands]
        invalid = [
            dict(epoch=""), dict(keys={"M": ""}), dict(keys={"B": None}),
            dict(formats={"status-left": ["", ""]}), dict(formats={"status-right": ["bad\x00", ""]}),
            dict(formats={"window-status-format": ["one"]}),
            dict(hooks={"-w": []}), dict(hooks={"-g": ["bad-name[1]"]}),
            dict(hooks={"-gw": ["pane-exited"]}), dict(hooks={"-gw": [1]}),
            dict(hooks={"-g": ["client-attached[4294967296]"]}),
            dict(watch=[]), dict(warnings=[{}]), dict(session_side=1),
            dict(resurrect={"key": ["old", "new"]}),
            dict(resurrect={"path": ["old", "new"], "restore": ["old", 0]}),
        ]
        for data in [[], {"epoch": server.epoch}, *(original | change for change in invalid)]:
            with self.subTest(data=data), server.writer():
                install.save(server, data)
                with self.assertRaisesRegex(TmuxError, "invalid installation metadata"):
                    install.clean(server, reload=False)
                self.assertEqual([self.s.run(*args) for args in commands], before)

    def test_save_only_registration_and_interrupted_install(self) -> None:
        self.s.cli("install")
        server = Server.connect(self.s.socket)
        self.s.run("set", "-g", "@agent-monitor-resurrect", "on",
                   ";", "set", "-g", resurrect.OPTION, str(resurrect.WRAPPER),
                   ";", "bind", "G", "display", "mine")
        data = install.manifest(server)
        data.pop("watch")
        data["keys"] = dict.fromkeys(data["keys"], "")
        data["resurrect"] = {"path": ["original", str(resurrect.WRAPPER)]}
        install.save(server, data)
        with self.assertRaisesRegex(TmuxError, "missing restore registration"):
            resurrect.original(server, quiet=True, restoring=True)
        self.s.cli("disable")
        self.assertEqual(self.s.run("show", "-gv", resurrect.OPTION), "original")
        self.assertNotIn("B", install.bindings(server))
        self.assertIn("mine", install.bindings(server)["G"])
        self.assertFalse(self.s.run("show", "-qv", "@am_watch"))

    def test_interrupted_cleanup(self) -> None:
        base = self.s.run("show", "-gv", "status-right")
        self.s.cli("install")
        self.s.run("set", "-su", "@am_epoch", ";", "set", "-pt", "%0", "@am_record", "bad\tfield")
        self.s.cli("disable")
        self.assertEqual(self.s.run("show", "-gv", "status-right"), base)
        self.assertNotIn("@am_", self.s.run("show", "-p"))
