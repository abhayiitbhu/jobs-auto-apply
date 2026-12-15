"""Yes/No pending answers must not land in shared skill or employer entries."""

import unittest

import jobs_auto_apply.answers  # noqa: F401  (avoids a circular import)
from jobs_auto_apply.pending_questions import _coerce_pending_user_answer
from jobs_auto_apply.question_groups import classify_question

JAVA_8 = "Do you have 8+ years of Backend experience with Java in large-scale, distributed environments?"
AGREEMENTS = (
    "Are you subject to any employment agreements and/or post-employment restrictions "
    "with your current employer or a past employer?"
)
YES_NO = {"kind": "radio", "options": ["Yes", "No"]}


class ThresholdYearsQuestionTest(unittest.TestCase):
    def test_threshold_question_is_not_the_skill_years_group(self):
        # "Do you have 8+ years ...?" is yes/no for one job's bar; a "No" there
        # must never become the Java years answer reused everywhere else.
        self.assertTrue(classify_question(JAVA_8).startswith("unique:"))
        self.assertTrue(
            classify_question("Do you have at least 5 years of experience in Python?").startswith("unique:")
        )

    def test_plain_years_question_still_groups(self):
        self.assertEqual(classify_question("How many years of experience do you have in Java?"), "skill:java")

    def test_yes_no_reply_stays_yes_no_on_a_yes_no_field(self):
        self.assertEqual(_coerce_pending_user_answer(JAVA_8, "No", YES_NO, None), "No")
        self.assertEqual(_coerce_pending_user_answer(JAVA_8, "yes", YES_NO, None), "Yes")


class EmploymentRestrictionQuestionTest(unittest.TestCase):
    def test_restriction_question_is_not_current_employer(self):
        self.assertNotEqual(classify_question(AGREEMENTS), "current_employer")
        self.assertNotEqual(
            classify_question("Do you have a non-compete with your current employer?"), "current_employer"
        )

    def test_employer_name_question_still_groups(self):
        self.assertEqual(classify_question("Current / Previous employer"), "current_employer")
        self.assertEqual(classify_question("Who is your current employer?"), "current_employer")


class NarrowSkillQuestionTest(unittest.TestCase):
    """A narrow skill must not share the answer of the broad one (a "0" would overwrite it)."""

    def test_in_years_suffix_is_not_a_skill(self):
        q = "How many years of experience do you have in {} (in Years)?"
        ids = {classify_question(q.format(t)) for t in ("Robotics", "ROS2")}
        ids.add(classify_question("How many years of Start up experience do you currently have (in Years)?"))
        self.assertEqual(len(ids), 3, ids)
        self.assertNotIn("skill:years", ids)

    def test_narrow_skills_keep_their_own_answer(self):
        self.assertNotEqual(classify_question("How many years of experience do you have in Aws Iot Core?"), "skill:aws")
        self.assertNotEqual(classify_question("Do you have experience in fine-tuning LLMs"), "skill_yesno:ai_ml")
        self.assertNotEqual(
            classify_question("How many years of experience do you have in AI Observability (in Years)?"),
            "skill:ai_ml",
        )

    def test_langgraph_years_is_not_generic_ai_years(self):
        q = "Relevant years of hands-on experience in LangGraph and modern AI orchestration frameworks"
        self.assertEqual(classify_question(q), "skill:langgraph")

    def test_broad_skills_still_group(self):
        self.assertEqual(classify_question("How many years of experience do you have in AWS?"), "skill:aws")
        self.assertEqual(classify_question("Do you have experience in LLMs?"), "skill_yesno:ai_ml")


class RangeAnswerTest(unittest.TestCase):
    def test_a_picked_option_is_stored_as_given(self):
        # "3 to 5 Years" was stored as "5", which would pick a higher chip next time.
        field = {"kind": "checkbox_group", "options": ["1 to 2 Years", "3 to 5 Years", "5 to 7 Years"]}
        stored = _coerce_pending_user_answer("Total Years of Exp in Kafka", "3 to 5 Years", field, None)
        self.assertEqual(stored, "3 to 5 Years")


if __name__ == "__main__":
    unittest.main()
