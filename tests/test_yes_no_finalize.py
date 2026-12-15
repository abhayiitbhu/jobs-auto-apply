import unittest

from jobs_auto_apply.answers.format_finalize import finalize_answer_for_field


class YesNoFinalizeTest(unittest.TestCase):
    def test_years_threshold_question_keeps_no(self):
        question = "Do you have 8+ years of backend experience?"
        field = {"kind": "radio", "input_type": "single_choice", "options": ["Yes", "No"], "label": question}
        self.assertEqual(finalize_answer_for_field(question, field, None, raw_answer="no"), ("No", "No"))


if __name__ == "__main__":
    unittest.main()
