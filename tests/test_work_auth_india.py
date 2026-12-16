import unittest

from jobs_auto_apply.ats.answers import match_option, work_auth_answer

INDIA = ["India"]
AUTH = "Are you currently authorized to work in the country outlined for this job?"


class WorkAuthIndiaOnlyTest(unittest.TestCase):
    def test_unclear_country_means_not_authorized(self):
        self.assertEqual(work_auth_answer(AUTH, "Riga, Latvia", INDIA), "No")
        self.assertEqual(work_auth_answer("Do you need visa sponsorship?", "Remote", INDIA), "Yes")

    def test_indian_city_is_india(self):
        self.assertEqual(work_auth_answer(AUTH, "Bengaluru", INDIA), "Yes")

    def test_your_country_is_residence(self):
        self.assertEqual(work_auth_answer("Are you authorized to work in your country?", "Remote", INDIA), "Yes")

    def test_sentence_options(self):
        options = [
            "I am authorized to work for any employer in the country outlined in this role",
            "My current work authorization requires a renewal or sponsorship now or in the future",
            "My status to work in the country in this role's location is unknown",
        ]
        self.assertEqual(match_option("No", options), options[1])
        self.assertEqual(match_option("Yes", options), options[0])


if __name__ == "__main__":
    unittest.main()
