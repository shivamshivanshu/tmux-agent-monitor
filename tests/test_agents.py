from unittest import TestCase

from monitor.agents import AGENTS
from monitor.model import Kind, WaitReason
from monitor.process import Process, recognize


class AgentTest(TestCase):
    def test_registry_covers_each_kind(self) -> None:
        self.assertEqual(set(AGENTS), set(Kind))
        for kind, agent in AGENTS.items():
            self.assertIs(agent.KIND, kind)

    def test_wait_reasons(self) -> None:
        request = "PermissionRequest"
        for kind, payload, expected in (
            (Kind.CLAUDE, {"hook_event_name": request, "tool_name": "AskUserQuestion"}, WaitReason.QUESTION),
            (Kind.CLAUDE, {"hook_event_name": request, "tool_name": "Bash"}, None),
            (Kind.CLAUDE, {"hook_event_name": request}, None),
            (Kind.CLAUDE, {"hook_event_name": "Notification", "notification_type": "permission_prompt"},
             WaitReason.PERMISSION),
            (Kind.CLAUDE, {"hook_event_name": "Notification", "notification_type": "elicitation_dialog"},
             WaitReason.QUESTION),
            (Kind.CLAUDE, {"hook_event_name": "Notification", "notification_type": "idle_prompt"}, None),
            (Kind.CLAUDE, {"hook_event_name": "Notification", "notification_type": []}, None),
            (Kind.CODEX, {"hook_event_name": request, "tool_name": "Bash"}, WaitReason.APPROVAL),
        ):
            with self.subTest(kind=kind, payload=payload):
                self.assertEqual(AGENTS[kind].wait_reason(payload), expected)

    def test_print_and_profile_share_a_flag(self) -> None:
        claude = Process(1, 0, 1, "tty", 1, "S", "100", "claude")
        codex = Process(1, 0, 1, "tty", 1, "S", "100", "codex")
        self.assertTrue(recognize(claude, ["claude", "-p", "review"]).headless)
        self.assertEqual(recognize(codex, ["codex", "-p", "review"]).kind, Kind.CODEX)
