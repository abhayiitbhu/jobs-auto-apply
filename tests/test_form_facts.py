"""Facts you stated win over a model's guess and over old saved answers."""

import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply import pending_questions as pq
from jobs_auto_apply.answers.draft import DraftResult
from jobs_auto_apply.answers.memory_store import save_answer
from jobs_auto_apply.answers.resolve import resolve_question_answers
from jobs_auto_apply.ats.answers import (
    _TOTAL_YEARS_RE,
    direct_answer,
    gender_option,
    nda_answer,
    notice_answer,
    years_option,
)
from jobs_auto_apply.config import load_config
from jobs_auto_apply.memory import load_memory
from jobs_auto_apply.pay_policy import ats_salary_answer
from jobs_auto_apply.pending_questions import _model_guessed_fact

ROOT = Path(__file__).resolve().parent.parent
VALUES = {"employer": "KNS Group", "website": "https://github.com/x", "job_title": "Consultant"}


def _job(location, remote=False):
    return SimpleNamespace(
        title="AI Engineer", company="Acme", description="", meta={"location": location, "remote": remote}
    )


class EmployerTest(unittest.TestCase):
    def test_wordings_that_ask_for_the_employer(self):
        for label in ("Currently working at?", "What is the name of your current employer?", "Current Organization"):
            self.assertEqual(direct_answer(label, VALUES), "KNS Group", label)

    def test_yes_no_questions_are_not_answered_with_a_name_or_link(self):
        self.assertIsNone(direct_answer("Are you currently employed by a Vista portfolio company?", VALUES))
        self.assertIsNone(direct_answer("Does your current employer know you are looking?", VALUES))
        self.assertEqual(direct_answer("Portfolio", VALUES), "https://github.com/x")


class YearsTest(unittest.TestCase):
    BANDS = ("Early career (<5 years)", "Developing (5-8 years)", "Advanced (8-14 years)", "Expert (14+ years)")

    def test_band_holds_the_real_years(self):
        self.assertTrue(
            _TOTAL_YEARS_RE.search("What experience range do you carry in your professional Software experience?")
        )
        self.assertEqual(years_option(4.5, list(self.BANDS)), self.BANDS[0])
        self.assertEqual(years_option(4.5, ["0-2 years", "3-5 years", "5+ years"]), "3-5 years")

    def test_one_skill_is_not_total_experience(self):
        self.assertFalse(_TOTAL_YEARS_RE.search("How many years of professional Golang experience do you have?"))


class NoticeTest(unittest.TestCase):
    def test_from_facts(self):
        self.assertEqual(notice_answer("What is your notice period", [], 0), "0 days, available immediately")
        self.assertEqual(notice_answer("Notice period in days", [], 0), "0")
        self.assertEqual(notice_answer("What is your earliest available start date?", [], 0), "Immediately")
        self.assertEqual(notice_answer("Notice period", ["Immediate", "30 days"], 0), "Immediate")
        self.assertEqual(notice_answer("Notice period", [], 30), "30 days")
        self.assertIsNone(notice_answer("Are you serving your notice period?", [], 0))
        self.assertIsNone(notice_answer("Why do you want to join?", [], 0))


class NdaTest(unittest.TestCase):
    def test_signs_only_when_asked_to_agree(self):
        rubrik = "Please Review the NDA and indicate your agreement by typing your full name below"
        self.assertEqual(nda_answer({"label": rubrik}, "Abhay Jain"), "Abhay Jain")
        agree = {"label": "Do you agree to our non-disclosure agreement?", "options": ["No", "Yes"]}
        self.assertEqual(nda_answer(agree, "Abhay Jain"), "Yes")
        self.assertIsNone(
            nda_answer({"label": "Have you signed an NDA with your employer?", "options": ["Yes", "No"]}, "A")
        )
        self.assertIsNone(nda_answer({"label": "Type your full name"}, "Abhay Jain"))


class GenderTest(unittest.TestCase):
    def test_stated_gender_only(self):
        options = ["Woman", "Man", "Non-binary", "Prefer not to answer"]
        self.assertEqual(gender_option("Please select your gender:", options, "Male"), "Man")
        self.assertEqual(gender_option("Gender", ["Female", "Male"], "Male"), "Male")
        self.assertIsNone(gender_option("Gender", options, ""))
        self.assertIsNone(gender_option("Do you identify as transgender?", ["Yes", "No"], "Male"))


class CurrentPayTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        comp = self.config.compensation
        comp.current_ctc_lpa, comp.current_fixed_lpa, comp.expected_ctc_lpa = 20, 18, 30

    def ask(self, label, location, **field):
        return ats_salary_answer(self.config, _job(location), label, field)

    def test_told_for_india_only(self):
        self.assertEqual(self.ask("What is your current compensation", "Bengaluru, India"), "20 LPA")
        self.assertEqual(self.ask("Current fixed CTC", "Mumbai / India", numeric=True), "18")
        self.assertEqual(self.ask("Current and expected CTC", "India"), "Current 20 LPA, expected 30 LPA")
        self.assertIsNone(self.ask("What is your current compensation", "Berlin, Germany"))
        self.assertIsNone(self.ask("What is your current compensation", "Remote"))
        self.assertIsNone(self.ask("Current salary (USD)", "India"))
        self.assertEqual(self.ask("Current Base Salary ***in numeric form***", "India"), "2000000")
        self.assertIsNone(self.ask("Other Salary Components", "India"))

    def test_unset_figure_is_left_for_you(self):
        self.config.compensation.current_ctc_lpa = 0
        self.assertIsNone(self.ask("Current CTC", "India"))


class FactsBeatSavedAnswersTest(unittest.TestCase):
    def test_current_city_and_notice_come_from_the_facts_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = load_config(ROOT / "config.example.yaml")
            config.base_dir = Path(tmp)
            config.llm.enabled = False
            (Path(tmp) / "profile").mkdir()
            facts = "current_location: Delhi\nnotice_period_days: 0\n"
            (Path(tmp) / "profile" / "application_facts.yaml").write_text(facts)
            shutil.copy(ROOT / "profile.example" / "resume_facts.yaml", Path(tmp) / "profile")
            either = "Please select the city you are currently residing or willing to relocate to"
            save_answer(config.base_dir, either, "Bengaluru", reviewed=True, source="manual")
            save_answer(config.base_dir, "How soon can you join us?", "Within 15th", reviewed=True, source="manual")
            fields = [
                {"label": x, "kind": "input"} for x in ("Current Location", "What is your notice period?", either)
            ]
            got = asyncio.run(
                resolve_question_answers(config, _job("India"), "", fields, interactive=False, defer_new=True)
            )
        self.assertEqual(got["Current Location"], "Delhi")
        self.assertEqual(got["What is your notice period?"], "Immediately available")
        self.assertEqual(got[either], "Bengaluru")


class PendingGuardTest(unittest.TestCase):
    def test_local_model_may_not_decide_facts_after_they_were_queued(self):
        for question in ("What experience range do you carry?", "Currently working at?"):
            self.assertTrue(_model_guessed_fact(question, "LLM+verified"))
            self.assertFalse(_model_guessed_fact(question, "RAG"))
        self.assertFalse(_model_guessed_fact("Why do you want this job?", "LLM+verified"))

    def test_auto_answer_is_not_saved_as_typed_by_you(self):
        question = "Do you like remote work?"
        for auto, expected in ((True, "claude"), (False, "manual")):
            with tempfile.TemporaryDirectory() as tmp:
                config = load_config(ROOT / "config.example.yaml")
                config.base_dir = Path(tmp)
                config.llm.enabled = config.llm.auto_answer_pending = auto
                config.llm.pending_model, config.llm.pending_batch_size = "claude-x", 1
                job = {"job_title": "Engineer", "company": "Acme", "job_url": "https://x/1", "job_id": "1"}
                pq.queue_unanswered(config.base_dir, source="ats", labels=[question], config=config, **job)
                with (
                    patch.object(pq, "draft_answer_for_field", return_value=DraftResult()),
                    patch.object(pq, "_claude_pending_answer", return_value="Yes"),
                    patch.object(pq, "_prompt_pending_group_action", return_value=("answer", "Yes")),
                ):
                    answered, _ = pq.answer_pending_groups_interactive(config.base_dir, config=config)
                self.assertEqual(answered, 1)
                saved = load_memory(config.base_dir)["question_answers"].values()
                self.assertEqual({e["source"] for e in saved}, {expected})


if __name__ == "__main__":
    unittest.main()
