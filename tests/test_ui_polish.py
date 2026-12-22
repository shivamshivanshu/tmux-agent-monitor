from types import SimpleNamespace
from unittest.mock import patch

from monitor import inventory, labels, picker, resume, scan, wezterm
from monitor.model import Event, Kind
from monitor.tmux import Server
from tests.support import TmuxTest


class PanelTest(TmuxTest):
    def setUp(self) -> None:
        super().setUp()
        self.s.run("set", "-s", "@am_epoch", "a" * 24)
        self.s.attach()
        self.server = Server.connect(self.s.socket)
        self.client, = inventory.clients(self.server)

    def test_labels_share_one_lookup_and_reject_embedded_records(self) -> None:
        self.s.agent("codex", "fixture")
        self.s.enqueue(Event.REQUEST)
        self.s.run("new-window", "-d", "sleep 600")
        self.s.agent("codex", "fixture", "%1")
        other = self.s.home / "dir\n%0\t123\t$0\tforged\t/tmp"
        other.mkdir(parents=True)
        self.s.run("new-window", "-d", "-c", str(other), str(self.s.home / "codex"), str(self.s.home / "%1"))
        self.s.capture_until("%2", "fixture")
        self.s.enqueue(Event.REQUEST, "%1")
        self.s.enqueue(Event.REQUEST, "%2")
        scan.reconcile(self.server, "manual")
        rows = inventory.rows(self.server)
        self.assertEqual(len(rows), 3)
        cache = labels.Labels(self.server)
        with patch.object(Server, "call", autospec=True, side_effect=Server.call) as calls, \
                patch.object(labels, "project", return_value="project") as project:
            cache.prepare(rows)
            cache.prepare(rows)
            names = [cache.name(row, row.ref.aliases[0]) for row in rows]
            self.assertEqual(names, ["project", "project", "first:2"])
            project.assert_called_once()
            calls.assert_called_once()

    def test_custom_labels_skip_project_lookups(self) -> None:
        self.s.agent("codex", "fixture")
        self.s.enqueue(Event.REQUEST)
        scan.reconcile(self.server, "manual")
        row, = inventory.rows(self.server)
        labels.save(self.server, row, "review")
        panel = picker.Picker(self.server, self.client, "session")
        with patch.object(Server, "call", autospec=True, side_effect=Server.call) as calls:
            panel.refresh()
            calls.assert_called_once()
            self.assertEqual(panel.selected.name, "review")
        panel.key("\t")
        panel.refresh()
        self.assertEqual(panel.selected.name, "first review")

    def test_saved_view_only_opens_the_selected_chat_from_the_keyboard(self) -> None:
        self.s.run("set", "-g", "@agent-monitor-resume", "manual")
        panel = picker.Picker(self.server, self.client, "wide")
        chats = tuple(resume.Chat(Kind.CODEX, str(i), "/tmp", "first", i, 0) for i in range(2))
        snapshot = resume.Snapshot(resume.generation("a" * 32, chats), chats, {})
        with patch.object(resume, "read", side_effect=[SimpleNamespace(latest=None), SimpleNamespace(latest=snapshot)]), \
                patch.object(resume, "open_chat") as launch:
            panel.key("r")
            self.assertFalse(panel.key("\n"))
            panel.key("\x1b")
            self.assertIsNone(panel.saved)
            panel.key("r")
            panel.key("k")
            self.assertFalse(panel.key(picker.Mouse(1)))
            self.assertFalse(panel.key(picker.Mouse(1, 1)))
            launch.assert_not_called()
            self.assertTrue(panel.key("\n"))
            launch.assert_called_once_with(self.server, self.client, snapshot, 1)

    def test_local_option_cannot_supply_consent(self) -> None:
        self.assertEqual(wezterm.configure(self.server, "summary", self.client.name), "summary queued")
        token = self.s.run("show", "-sqv", wezterm.OPTION)
        self.s.run("set", "-su", wezterm.OPTION, ";", "set", "-pt", "%0", wezterm.OPTION, token)
        with self.server.writer(), patch.object(wezterm, "deliver") as deliver:
            self.assertFalse(wezterm.subscriptions(self.server)[1])
            wezterm.clear(self.server)
            deliver.assert_not_called()

    def test_malformed_pane_defers_publication_until_a_complete_retry(self) -> None:
        self.s.agent("codex", "fixture")
        self.s.enqueue(Event.REQUEST)
        self.assertEqual(wezterm.configure(self.server, "summary", self.client.name), "summary queued")
        scan.reconcile(self.server, "manual")
        before = wezterm.load(self.server)
        call = Server.call

        alias = call(self.server, "list-panes", "-a", "-F", inventory.FORMAT).split("\t")
        alias[0] = "$1"
        alias[inventory.FIELDS.index("@am_record")] = "broken"

        def corrupted(server: Server, *args: str) -> str:
            result = call(server, *args)
            return result + "\n" + extra if "list-panes" in args else result

        with self.server.writer():
            for extra in ("malformed", "\t".join(alias)):
                with patch.object(Server, "call", corrupted):
                    self.assertFalse(wezterm.publish(self.server, 0))
                self.assertEqual(wezterm.load(self.server), before)
            self.assertTrue(wezterm.publish(self.server, 0))
            with patch.object(Server, "call", autospec=True, side_effect=call) as calls:
                self.assertFalse(wezterm.publish(self.server, 0))
                self.assertEqual(calls.call_count, 2)
