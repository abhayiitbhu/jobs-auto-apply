import unittest
from dataclasses import dataclass, field
from unittest import mock

from jobs_auto_apply import llm_answers, pending_questions
from jobs_auto_apply.config import LLMConfig


@dataclass
class _Config:
    llm: LLMConfig = field(default_factory=lambda: LLMConfig(enabled=True, pending_model="claude-x"))


class ClaudePendingTest(unittest.TestCase):
    def setUp(self):
        self.entry: dict = {}
        self.seen: list = []
        self.confidence = 0.97
        data = {"questions": {pending_questions.question_key("Q?"): self.entry}}

        def decide(config, **_):
            self.seen.append(config.llm)
            return llm_answers.LLMDecision(answer="Yes", confidence=self.confidence, canonical=None)

        for target, value in (
            ("jobs_auto_apply.pending_questions._load", lambda *a: data),
            ("jobs_auto_apply.pending_questions._save", lambda *a: None),
            ("jobs_auto_apply.llm_answers.generate_llm_decision", decide),
            ("jobs_auto_apply.answers.llm_policy.effective_min_confidence", lambda *a: 0.92),
        ):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self):
        return pending_questions._claude_pending_answer(None, _Config(), "Q?", {"kind": "radio"})

    def test_confident_answer_uses_claude_without_verifier(self):
        self.assertEqual(self.ask(), "Yes")
        llm = self.seen[0]
        self.assertEqual((llm.provider, llm.model, llm.verifier_enabled), ("anthropic", "claude-x", False))

    def test_unsure_question_is_paid_for_once(self):
        self.confidence = 0.3
        self.assertIsNone(self.ask())
        self.assertIsNone(self.ask())
        self.assertEqual(len(self.seen), 1)

    def test_batch_makes_one_call_and_skips_free_text(self):
        calls = []

        def batch(config, items):
            calls.append([q for q, _ in items])
            return [llm_answers.LLMDecision(answer="Yes", confidence=0.97, canonical=None) for _ in items]

        radio = {"kind": "radio", "options": ["Yes", "No"]}
        items = [("A?", radio), ("B?", radio), ("Essay?", {"kind": "textarea"})]
        with mock.patch("jobs_auto_apply.llm_answers.generate_llm_decisions_batch", batch):
            out = pending_questions._claude_pending_answers_batch(None, _Config(), items)
        self.assertEqual(calls, [["A?", "B?"]])
        self.assertEqual(out, {"A?": "Yes", "B?": "Yes"})

    def test_batch_leaves_missing_items_for_single_fallback(self):
        radio = {"kind": "radio", "options": ["Yes", "No"]}
        decisions = [llm_answers.LLMDecision(answer="Yes", confidence=0.97, canonical=None), None]
        with mock.patch("jobs_auto_apply.llm_answers.generate_llm_decisions_batch", lambda c, i: decisions):
            out = pending_questions._claude_pending_answers_batch(None, _Config(), [("A?", radio), ("B?", radio)])
        self.assertEqual(out, {"A?": "Yes"})


if __name__ == "__main__":
    unittest.main()
