"""Location radios answer with one of the offered options, never a city that is not there."""

import unittest
from pathlib import Path
from unittest.mock import patch

# Must load first: importing rag_answers directly hits a circular import.
import jobs_auto_apply.answers  # noqa: F401
from jobs_auto_apply import rag_answers
from jobs_auto_apply.config import load_config

ROOT = Path(__file__).resolve().parents[1]
FACTS = {
    "current_location": "Delhi",
    "willing_to_relocate": "Yes",
    "preferred_locations": ["Delhi NCR", "Bangalore", "Hyderabad", "Pune"],
}


class LocationOptionTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        p = patch("jobs_auto_apply.rag_answers.load_application_facts", return_value=dict(FACTS))
        p.start()
        self.addCleanup(p.stop)

    def _answer(self, question, options):
        field = {"kind": "radio", "label": question, "options": options}
        return rag_answers.generate_rag_answer(self.config, question=question, field=field)

    def test_current_city_not_listed_picks_others(self):
        self.assertEqual(self._answer("Your Current Location", ["Others"]), "Others")
        self.assertEqual(self._answer("What is your current location?", ["Bengaluru", "Pune", "Others"]), "Others")

    def test_current_city_listed_is_picked(self):
        self.assertEqual(
            self._answer("What is your current location?", ["Bengaluru", "Delhi / NCR", "Others"]), "Delhi / NCR"
        )

    def test_relocate_choice_picks_a_preferred_option(self):
        got = self._answer("Which of these locations are you willing to relocate to?", ["Bengaluru", "Pune", "Chennai"])
        self.assertIn(got, ("Bengaluru", "Pune"))


if __name__ == "__main__":
    unittest.main()
