import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.config import load_config
from jobs_auto_apply.llm_answers import _parse_llm_json, generate_llm_decision

ROOT = Path(__file__).resolve().parents[1]
QUESTION = "How many years of hands-on experience do you have building GenAI apps?"
FIELD = {"kind": "text", "input_type": "years_numeric", "label": QUESTION, "platform": "naukri"}


class _NullGate:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class ParseLlmJsonTest(unittest.TestCase):
    def test_json_that_is_not_an_object_is_not_parsed(self):
        # A model told "reply with a single integer" sends 7, which is valid JSON but no object.
        for reply in ("7", "7.5", '["7"]', '"7"'):
            self.assertIsNone(_parse_llm_json(reply), reply)

    def test_object_still_parses(self):
        self.assertEqual(_parse_llm_json('{"answer": "7", "confidence": 0.9}'), ("7", 0.9, None))


class BareNumberReplyTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        self.seen = {}

    def _decide(self, reply: str):
        seen = self.seen

        class Model:
            def invoke(self, messages):
                seen["system"] = messages[0].content
                return SimpleNamespace(content=reply)

        with (
            patch.object(llm_answers, "_chat_model", return_value=Model()),
            patch.object(llm_answers, "_ollama_gate", return_value=_NullGate()),
        ):
            return generate_llm_decision(
                self.config, question=QUESTION, field=dict(FIELD), similar_answers=[], profile_context="profile"
            )

    def test_bare_number_reply_falls_back_to_plain_text(self):
        decision = self._decide("7")
        self.assertIsNotNone(decision)
        self.assertEqual(decision.answer, "7")

    def test_format_rules_are_said_to_apply_inside_the_json(self):
        self._decide('{"answer": "7", "confidence": 0.9}')
        tail = self.seen["system"].split("=== END FORM FIELD ===")[-1]
        self.assertIn('"answer"', tail)
        self.assertIn("JSON", tail)


if __name__ == "__main__":
    unittest.main()
