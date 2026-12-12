"""A recorded last working day is answered even after the notice period ends."""

import unittest
from pathlib import Path
from unittest.mock import patch

# Must load first: importing rag_answers directly hits a circular import.
import jobs_auto_apply.answers  # noqa: F401
from jobs_auto_apply import rag_answers
from jobs_auto_apply.answers import validation
from jobs_auto_apply.config import load_config
from jobs_auto_apply.naukri.questions import _coerce_date_answer

ROOT = Path(__file__).resolve().parents[1]
FACTS = {"serving_notice": False, "notice_period_days": 0, "last_working_day": "31/01/2026"}
Q = "What is your last working day?"
FIELD = {"kind": "text", "label": Q}


class LastWorkingDayTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        for target in (
            "jobs_auto_apply.rag_answers.load_application_facts",
            "jobs_auto_apply.answers.config_answers.load_application_facts",
            "jobs_auto_apply.profile.application_facts.load_application_facts",
        ):
            p = patch(target, return_value=dict(FACTS))
            p.start()
            self.addCleanup(p.stop)

    def test_rag_answers_with_recorded_date(self):
        got = rag_answers.generate_rag_answer(self.config, question=Q, field=FIELD)
        self.assertEqual(got, "31/01/2026")

    def test_saved_date_matching_facts_is_usable(self):
        self.assertTrue(validation.saved_answer_fits_field("31/01/2026", FIELD, self.config))

    def test_saved_date_differing_from_facts_is_rejected(self):
        self.assertFalse(validation.saved_answer_fits_field("15/03/2026", FIELD, self.config))

    def test_date_picker_uses_recorded_date(self):
        self.assertEqual(_coerce_date_answer(Q, "Immediately", self.config), "31/01/2026")

    def test_joining_date_does_not_use_past_date(self):
        got = _coerce_date_answer("Date of joining", "Immediately", self.config)
        self.assertNotEqual(got, "31/01/2026")


if __name__ == "__main__":
    unittest.main()
