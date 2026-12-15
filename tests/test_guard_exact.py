import unittest
from unittest.mock import patch

from jobs_auto_apply import answers  # noqa: F401  (import order avoids a cycle)
from jobs_auto_apply.answers import guard
from jobs_auto_apply.answers.memory_store import memory_key

QUESTION = "Do you have strong experience with AWS services (e.g., MSK, EC2, RDS, DynamoDB, S3, Lambda)?"


class ExactSavedAnswerTest(unittest.TestCase):
    def test_answer_you_gave_for_this_question_is_trusted(self):
        # Answers are stored as "unique:<hash>"; the trust check looked for the bare hash only,
        # so an answer you typed for an unlisted fact question was never used.
        key = memory_key(QUESTION)
        self.assertTrue(key.startswith("unique:"))
        store = {key: {"answer": "Yes", "source": "manual", "question": QUESTION}}
        with (
            patch.object(guard, "is_fact_question", return_value=True),
            patch.object(guard, "question_is_unlisted", return_value=True),
        ):
            self.assertEqual(guard.saved_source(store, QUESTION, "Yes"), "manual")
            self.assertTrue(guard.saved_answer_allowed(None, store, QUESTION, "manual"))
            # Not a person's answer: still not trusted.
            self.assertFalse(guard.saved_answer_allowed(None, store, QUESTION, "LLM"))

    def test_look_alike_answer_is_not_trusted(self):
        store = {"skill:java": {"answer": "4", "source": "manual", "question": "Years of Java?"}}
        with (
            patch.object(guard, "is_fact_question", return_value=True),
            patch.object(guard, "question_is_unlisted", return_value=True),
        ):
            self.assertFalse(guard.saved_answer_allowed(None, store, QUESTION, "manual"))


class LookAlikeQueueTest(unittest.TestCase):
    """An answer the fill step refuses must not count as covering the question, or it is never asked."""

    VOICE = "How many years of experience do you have in building Voice AI applications?"

    def _patches(self, store, saved):
        from jobs_auto_apply import pending_questions as pq

        return (
            patch.object(pq, "load_memory", return_value={"question_answers": store}),
            patch.object(pq, "get_saved_answer", return_value=saved),
            patch.object(guard, "is_fact_question", return_value=True),
            patch.object(guard, "question_is_unlisted", return_value=True),
        )

    def test_look_alike_answer_does_not_cover_unlisted_fact_question(self):
        from pathlib import Path

        from jobs_auto_apply import pending_questions as pq

        store = {"skill:voicebot": {"answer": "2", "source": "manual", "question": "Years in Voicebot?"}}
        a, b, c, d = self._patches(store, "2")
        with a, b, c, d:
            self.assertFalse(
                pq._saved_answer_covers_field(
                    Path("/nonexistent"), self.VOICE, {"kind": "text", "input_type": "years_numeric"}, None
                )
            )

    def test_exact_answer_still_covers(self):
        from pathlib import Path

        from jobs_auto_apply import pending_questions as pq

        store = {memory_key(self.VOICE): {"answer": "2", "source": "manual", "question": self.VOICE}}
        a, b, c, d = self._patches(store, "2")
        with a, b, c, d:
            self.assertTrue(
                pq._saved_answer_covers_field(
                    Path("/nonexistent"), self.VOICE, {"kind": "text", "input_type": "years_numeric"}, None
                )
            )


class GroupedHumanAnswerTest(unittest.TestCase):
    """Wordings that share a group entry (skill:ai_ml) must each keep the answer the user gave for them."""

    VOICE = "How many years of experience do you have in building Voice AI applications?"
    BOT = "How many years of experience do you have in building AI agents?"

    def setUp(self):
        import tempfile
        from pathlib import Path

        self.base = Path(tempfile.mkdtemp())
        (self.base / "data").mkdir()

    def _usable(self, question):
        from jobs_auto_apply.answers.memory_store import get_saved_answer
        from jobs_auto_apply.memory import load_memory

        store = load_memory(self.base).get("question_answers", {})
        field = {"kind": "text", "input_type": "years_numeric"}
        saved = get_saved_answer(self.base, question, field, answers=store)
        return guard.usable_saved_answer(self.base, store, question, saved)[0]

    def test_each_wording_keeps_its_own_answer(self):
        from jobs_auto_apply.answers.memory_store import save_answer

        self.assertEqual(memory_key(self.VOICE), memory_key(self.BOT))  # one group entry
        with patch.object(guard, "question_is_unlisted", return_value=True):
            self.assertIsNone(self._usable(self.VOICE))
            save_answer(self.base, self.VOICE, "2", source="manual")
            self.assertEqual(self._usable(self.VOICE), "2")
            save_answer(self.base, self.BOT, "1", source="manual")
            self.assertEqual(self._usable(self.BOT), "1")
            self.assertEqual(self._usable(self.VOICE), "2")

    def test_group_entry_answered_for_this_wording_counts(self):
        # Answers saved before per-wording entries existed: the group entry's own question is exact.
        from jobs_auto_apply.memory import mutate_memory

        def seed(data):
            data.setdefault("question_answers", {})[memory_key(self.BOT)] = {
                "question": self.BOT,
                "answer": "1",
                "source": "manual",
            }

        mutate_memory(self.base, seed)
        with patch.object(guard, "question_is_unlisted", return_value=True):
            self.assertEqual(self._usable(self.BOT), "1")
            self.assertIsNone(self._usable(self.VOICE))

    def test_llm_answer_gets_no_exact_entry(self):
        from jobs_auto_apply.answers.memory_store import save_answer

        with patch.object(guard, "question_is_unlisted", return_value=True):
            save_answer(self.base, self.VOICE, "3", source="LLM")
            self.assertIsNone(self._usable(self.VOICE))


if __name__ == "__main__":
    unittest.main()
