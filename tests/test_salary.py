import unittest

from jobs_auto_apply.salary import extract_salary_from_text, job_eligibility

PAGE = (
    "Software Engineer\n₹7.2L – ₹9L • No equity\n"
    "More jobs at\nAcme\nDesigner\n₹6L – ₹7L\n"
    "Similar Jobs\nOther\n₹25L – ₹35L\nElsewhere\n$250k – $270k"
)


class SalaryEligibilityTest(unittest.TestCase):
    def test_own_salary_beats_other_jobs_on_the_page(self):
        got = job_eligibility(meta={"listed_salary": "₹7.2L – ₹9L"}, modal=PAGE)
        self.assertFalse(got["salary_eligible"])

    def test_listed_inr_salary_is_not_overridden_by_dollar_amounts(self):
        got = job_eligibility(jd="₹6L – ₹10L\nWe raised $500k seed")
        self.assertFalse(got["salary_eligible"])

    def test_high_own_salary_passes(self):
        got = job_eligibility(meta={"listed_salary": "₹30L – ₹40L"}, modal=PAGE)
        self.assertTrue(got["salary_eligible"])

    def test_dollar_only_salary_still_passes(self):
        self.assertTrue(job_eligibility(meta={"listed_salary": "$120k – $150k"})["salary_eligible"])

    def test_derived_dollar_amount_does_not_override_on_recheck(self):
        jd = "We raised $500k. ₹10L - ₹12L"
        meta = job_eligibility(jd=jd)
        self.assertFalse(job_eligibility(jd=jd, meta=meta)["salary_eligible"])

    def test_small_rupee_bonus_does_not_reject_dollar_job(self):
        self.assertTrue(job_eligibility(jd="$150k – $180k\nReferral bonus ₹5,000")["salary_eligible"])

    def test_monthly_period_is_kept_with_the_salary(self):
        own = extract_salary_from_text("₹2L - ₹3L per month")
        self.assertTrue(job_eligibility(meta={"listed_salary": own})["salary_eligible"])

    def test_development_is_not_a_monthly_hint(self):
        self.assertFalse(job_eligibility(jd="Backend development\n₹6L - ₹9L")["salary_eligible"])

    def test_old_stored_salary_is_used_when_text_has_none(self):
        got = job_eligibility(jd="Great team", meta={"salary_display": "₹6L - ₹9L"})
        self.assertFalse(got["salary_eligible"])


if __name__ == "__main__":
    unittest.main()
