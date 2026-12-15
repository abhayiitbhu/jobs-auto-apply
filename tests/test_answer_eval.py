import json
import tempfile
import unittest
from pathlib import Path

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.answer_eval import build_gold_set, score_answer
from jobs_auto_apply.config import load_config

ROOT = Path(__file__).resolve().parents[1]


class ScoreAnswerTest(unittest.TestCase):
    def test_years_may_differ_by_rounding(self):
        self.assertTrue(score_answer("4.5", "4"))
        self.assertTrue(score_answer("4 years", "4.5"))
        self.assertFalse(score_answer("2", "1"))

    def test_yes_no_reads_first_word(self):
        self.assertTrue(score_answer("Yes, I have used it", "Yes"))
        self.assertFalse(score_answer("No", "Yes"))

    def test_immediate_means_zero_notice(self):
        self.assertTrue(score_answer("Immediately", "0"))
        self.assertTrue(score_answer("0 days", "Immediately"))

    def test_range_labels_hold_numbers(self):
        self.assertTrue(score_answer("4.5", "0-5yrs"))
        self.assertTrue(score_answer("4.5", "3 to 5 Years"))
        self.assertFalse(score_answer("4.5", "Less than 3 years"))

    def test_text_matches_or_contains(self):
        self.assertTrue(score_answer("Delhi NCR", "Delhi"))
        self.assertTrue(score_answer("11/12/2026", "11/12/2026"))
        self.assertFalse(score_answer("", "Delhi"))
        self.assertFalse(score_answer("Mumbai", "Delhi"))


class BuildGoldSetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.config = load_config(ROOT / "config.example.yaml")
        self.config.base_dir = base
        memory = {
            "question_answers": {
                "skill:java": {"question": "Years in Java?", "answer": "4", "source": "manual"},
                "skill:go": {"question": "Years in Go?", "answer": "3", "source": "LLM"},
                "long": {"question": "Why us?", "answer": "x" * 80, "source": "manual"},
                "skill:python": {
                    "question": "Years in Python?",
                    "answer": "4",
                    "source": "LLM",
                    "examples": ["Python experience in years?"],
                },
            }
        }
        (base / self.config.paths.user_memory).parent.mkdir(parents=True, exist_ok=True)
        (base / self.config.paths.user_memory).write_text(json.dumps(memory))
        self.config.memory_corrections_path.write_text(
            json.dumps({"manual_answers": {"Python experience in years?": "4.5", "Have you used Rust?": "No"}})
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_trusted_short_answers_and_corrections(self):
        gold = {item.question: item.answer for item in build_gold_set(self.config)}
        self.assertEqual(
            gold,
            {"Years in Java?": "4", "Years in Python?": "4.5", "Have you used Rust?": "No"},
        )

    def test_saved_variants_are_excluded_from_examples(self):
        item = next(i for i in build_gold_set(self.config) if i.question == "Years in Python?")
        self.assertEqual(item.exclude, ["python experience in years?", "years in python?"])


if __name__ == "__main__":
    unittest.main()
