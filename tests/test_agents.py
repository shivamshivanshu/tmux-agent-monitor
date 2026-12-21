from unittest import TestCase

from monitor.agents import AGENTS
from monitor.model import Kind
from monitor.process import Process, recognize


class AgentTest(TestCase):
    def test_registry_covers_each_kind(self) -> None:
        self.assertEqual(set(AGENTS), set(Kind))
        for kind, agent in AGENTS.items():
            self.assertIs(agent.KIND, kind)

    def test_print_and_profile_share_a_flag(self) -> None:
        claude = Process(1, 0, 1, "tty", 1, "S", "100", "claude")
        codex = Process(1, 0, 1, "tty", 1, "S", "100", "codex")
        self.assertTrue(recognize(claude, ["claude", "-p", "review"]).headless)
        self.assertEqual(recognize(codex, ["codex", "-p", "review"]).kind, Kind.CODEX)
