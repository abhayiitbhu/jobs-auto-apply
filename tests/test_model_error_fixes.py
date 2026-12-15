import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.answers import llm_policy
from jobs_auto_apply.answers.fields import enrich_field_for_llm, infer_field_input_type, is_numeric_ctc_question
from jobs_auto_apply.answers.format_finalize import finalize_answer_for_field
from jobs_auto_apply.config import load_config
from jobs_auto_apply.llm_answers import generate_llm_decision

ROOT = Path(__file__).resolve().parents[1]


def _field(label: str) -> dict:
    return enrich_field_for_llm({"kind": "text", "label": label})


class QuestionTypeTest(unittest.TestCase):
    def test_total_experience_and_skill_years_are_years(self):
        for label in (
            "Total Experience",
            "What is your Total IT Experience ?",
            "Experience into Django",
            "Total Years of Exp in Kafka",
        ):
            self.assertEqual(infer_field_input_type(label, {"kind": "text"}), "years_numeric", label)

    def test_yes_no_experience_question_stays_text(self):
        self.assertEqual(infer_field_input_type("Do you have experience in Angular?", {"kind": "text"}), "short_text")

    def test_bare_ctc_question_is_numeric(self):
        self.assertTrue(is_numeric_ctc_question("What is your CTC?"))
        self.assertTrue(is_numeric_ctc_question("Current CTC"))
        self.assertFalse(is_numeric_ctc_question("Is the CTC negotiable for you?"))


class FinalizeTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")

    def test_numbers_kept_for_years_and_ctc(self):
        self.assertEqual(
            finalize_answer_for_field("Total Experience", _field("Total Experience"), self.config, raw_answer="4.5"),
            ("4.5", "4.5"),
        )
        self.assertEqual(
            finalize_answer_for_field("What is your CTC?", _field("What is your CTC?"), self.config, raw_answer="38"),
            ("38", "38"),
        )

    def test_location_yes_no_question_takes_yes_or_no(self):
        label = "Are you currently located in Mumbai?"
        self.assertEqual(finalize_answer_for_field(label, _field(label), self.config, raw_answer="No"), ("No", "No"))

    def test_location_value_question_still_rejects_yes_no(self):
        label = "Your Current Location"
        self.assertIsNone(finalize_answer_for_field(label, _field(label), self.config, raw_answer="No"))

    def test_recorded_last_working_day_is_accepted(self):
        label = "Last working day?"
        with patch("jobs_auto_apply.answers.validation.recorded_last_working_day", return_value="11/12/2026"):
            self.assertEqual(
                finalize_answer_for_field(label, _field(label), self.config, raw_answer="11/12/2026"),
                ("11/12/2026", "11/12/2026"),
            )


class _Model:
    def __init__(self, reply: str):
        self.reply = reply

    def invoke(self, _messages):
        return SimpleNamespace(content=self.reply)


class _NullGate:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class ReplyHandlingTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")

    def _decide(self, reply: str, label: str):
        with (
            patch.object(llm_answers, "_chat_model", return_value=_Model(reply)),
            patch.object(llm_answers, "_ollama_gate", return_value=_NullGate()),
            patch.object(llm_answers, "_build_application_context", return_value="profile"),
        ):
            return generate_llm_decision(self.config, question=label, field=_field(label), similar_answers=[])

    def test_false_means_no(self):
        decision = self._decide(
            '{"answer":"False","canonical":"False","confidence":0.9}', "Have you applied here in the last year?"
        )
        self.assertEqual(decision.answer, "No")

    def test_unfit_json_answer_is_never_filled_as_raw_text(self):
        decision = self._decide('{"answer":"Yes","canonical":"Yes","confidence":0.9}', "Your Current Location")
        self.assertIsNone(decision)


class NewExperiencePolicyTest(unittest.TestCase):
    def test_unlisted_skill_needs_rule_or_past_answer(self):
        config = load_config(ROOT / "config.example.yaml")
        config.llm.provider = "ollama"
        label = "How many years of experience do you have in Amazon bedrock?"
        decision = SimpleNamespace(answer="0", confidence=1.0, canonical="0")
        with (
            patch.object(llm_policy, "is_new_experience_question", return_value=True),
            patch.object(llm_policy, "_verifier_backs_answer", side_effect=AssertionError("verifier must not decide")),
        ):
            accepted, _, _ = llm_policy.llm_decision_acceptable(config, decision, question=label, field=_field(label))
        self.assertFalse(accepted)


if __name__ == "__main__":
    unittest.main()
