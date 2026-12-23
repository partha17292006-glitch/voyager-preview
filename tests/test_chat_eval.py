"""Contract tests for the chat corpus and the offline planner replay."""
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation.chat_cases import CHATS, GROUPS, FLIGHT
from evaluation.chat_eval import assess, guide, run


class ConversationChecks(unittest.TestCase):
    def test_guide_and_conversations_match(self):
        self.assertEqual(len(CHATS), len({c.name for c in CHATS}))
        self.assertEqual({c.name.split("-")[0] for c in CHATS}, set(GROUPS))
        self.assertTrue(all(len(c.turns) >= 2 for c in CHATS))
        path = Path(__file__).resolve().parents[1] / "evaluation" / "CHAT_SCENARIOS.md"
        self.assertEqual(path.read_text(encoding="utf-8"), guide())

    def test_nonempty_reply_alone_does_not_pass(self):
        errors = assess(FLIGHT, {"reply": "Here are the flights."}, [], [], set())
        for failure in ["providers", "visible", "departure_date", "rows"]:
            self.assertTrue(any(failure in e for e in errors))

    @patch("evaluation.chat_eval.make_model", side_effect=AssertionError("offline must not use an API key"))
    def test_all_synthetic_conversations(self, _):
        result = run(CHATS)
        self.assertEqual(len(result["chats"]), len(CHATS))
        for case, actual in zip(CHATS, result["chats"]):
            self.assertEqual(len(case.turns), len(actual["turns"]))
            for row in actual["turns"]:
                with self.subTest(chat=case.name, turn=row["turn"]):
                    self.assertFalse(row["errors"], row["errors"])
