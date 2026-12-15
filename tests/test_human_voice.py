import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.answers.labels import is_why_company_question
from jobs_auto_apply.llm_answers import HUMAN_VOICE, generate_join_reason, humanize


class PitchQuestionTest(unittest.TestCase):
    def test_pitch_questions_are_answered_per_job(self):
        # Labels seen on live Ashby/Greenhouse forms, plus common variants.
        for label in (
            "Please share a non-AI version of why you are a great fit for this role and Oscilar.",
            "Tell us about you and why you're excited to apply to this specific role",
            "Tell us about a project you're proud of!",
            "What interests you in Coder?",
            "Why are you a good fit for this position?",
            "What makes you a strong fit for the team?",
            "Tell us about yourself",
            "Why do you want to join us?",
        ):
            self.assertTrue(is_why_company_question(label), label)

    def test_facts_are_not_pitch_questions(self):
        for label in (
            "How many years of Java experience do you have?",
            "What is your notice period?",
            "Are you able to work until 12 am IST when needed?",
            "Full legal name",
        ):
            self.assertFalse(is_why_company_question(label), label)


class LongAnswerTest(unittest.TestCase):
    def test_long_pitch_is_not_mistaken_for_a_short_field(self):
        from jobs_auto_apply.answers.validation import needs_review_answer

        pitch = "I built the KYC OCR pipeline at Paytm and payment APIs at Decentro. " * 3
        # "non-AI" contains "no" and "know" contains "no": neither is a yes/no question.
        self.assertFalse(
            needs_review_answer("Please share a non-AI version of why you are a great fit for this role.", pitch)
        )
        self.assertFalse(needs_review_answer("What should we know about you?", pitch))
        # A real yes/no question still rejects a paragraph.
        self.assertTrue(needs_review_answer("Are you comfortable with night shifts? Yes or no", pitch))


class HumanizeTest(unittest.TestCase):
    def test_strips_ai_tells(self):
        text = "I built a payments API — it handled 2M requests a day — and I'm keen to do more."
        self.assertNotIn("—", humanize(text))
        self.assertIn("payments API", humanize(text))
        self.assertEqual(humanize("“Quoted” and ‘single’"), "\"Quoted\" and 'single'")
        self.assertEqual(humanize("2–5 years"), "2–5 years")

    def test_keeps_markdown_bold_and_paragraphs(self):
        text = "Hi team,\n\nI worked at **Paytm**.\n\nAbhay"
        self.assertEqual(humanize(text), text)


class PolishTest(unittest.TestCase):
    def test_ai_phrases_found(self):
        from jobs_auto_apply.llm_answers import ai_phrases

        text = "Aligning well with your mission, I'm excited to leverage my track record."
        self.assertEqual(ai_phrases(text), ["aligning well with", "excited", "leverage", "track record"])
        self.assertEqual(ai_phrases("I built the Kafka pipeline at Paytm."), [])

    def test_rewrites_once_when_ai_phrases_remain(self):
        from jobs_auto_apply.llm_answers import polish

        prompts = []

        class Model:
            def invoke(self, messages):
                prompts.append(messages[-1].content)
                return SimpleNamespace(
                    content="I built the Kafka pipeline at Paytm, and fraud checks are close to that."
                )

        with patch.object(llm_answers, "_ollama_gate", return_value=_NullGate()):
            out = polish(Model(), SimpleNamespace(), "I'm excited to leverage my skills.")
        self.assertEqual(len(prompts), 1)
        self.assertIn("excited", prompts[0])
        self.assertTrue(out.startswith("I built"))
        with patch.object(llm_answers, "_ollama_gate", return_value=_NullGate()):
            self.assertEqual(polish(Model(), SimpleNamespace(), "Plain text."), "Plain text.")
        self.assertEqual(len(prompts), 1)  # clean text costs no call


class JoinReasonTest(unittest.TestCase):
    def test_answers_the_question_asked_in_human_voice(self):
        seen = {}

        class Model:
            def invoke(self, messages):
                seen["system"], seen["human"] = messages[0].content, messages[1].content
                return SimpleNamespace(content="I built Kafka pipelines at Paytm — and want to do it here.")

        config = SimpleNamespace(user=SimpleNamespace(name="Ada"))
        question = "Tell us about a project you're proud of!"
        with (
            patch.object(llm_answers, "_chat_model", return_value=Model()),
            patch.object(llm_answers, "_build_application_context", return_value="profile"),
            patch.object(llm_answers, "_ollama_gate", return_value=_NullGate()),
            patch.object(llm_answers, "_scrub_unearned_credentials", side_effect=lambda t, _c: t),
        ):
            text = generate_join_reason(config, job_title="SDE", company="Acme", question=question)
        self.assertIn(question, seen["system"] + seen["human"])
        self.assertIn(HUMAN_VOICE, seen["system"])
        self.assertNotIn("—", text)


class _NullGate:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


if __name__ == "__main__":
    unittest.main()
