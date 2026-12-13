"""Answers must not claim experience the profile does not have."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import jobs_auto_apply.answers  # noqa: F401  (avoids a circular import)
from jobs_auto_apply import llm_answers
from jobs_auto_apply.question_groups import classify_question

FACTS = {"skill_years": {"angular": 1, "react": 0}}


class ArchitectureRuleTest(unittest.TestCase):
    def test_qualified_architecture_is_not_generic_architecture(self):
        for topic in ("Micro-Frontend Architecture", "Data Architecture", "Network Architecture"):
            q = f"How many years of experience do you have in {topic}?"
            self.assertNotEqual(classify_question(q), "skill:architecture", q)

    def test_software_architecture_still_matches(self):
        for topic in ("Software Architecture", "System Architecture", "Architecture", "Technical Architecture"):
            q = f"How many years of experience do you have in {topic}?"
            self.assertEqual(classify_question(q), "skill:architecture", q)


class YesToSkillOptionsTest(unittest.TestCase):
    def _map(self, options):
        with (
            patch("jobs_auto_apply.profile.application_facts.load_application_facts", return_value=FACTS),
            patch.object(llm_answers, "_chat_model", side_effect=AssertionError("LLM must not pick a skill")),
        ):
            return llm_answers.map_answer_to_option(
                SimpleNamespace(), question="Do you have experience in Angular/React?", options=options, answer="Yes"
            )

    def test_yes_picks_the_skill_with_experience(self):
        self.assertEqual(self._map(["React", "Angular"]), "Angular")

    def test_yes_picks_nothing_when_every_offered_skill_is_zero(self):
        self.assertIsNone(self._map(["React"]))
