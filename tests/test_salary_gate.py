import unittest
from pathlib import Path

from jobs_auto_apply.config import load_config
from jobs_auto_apply.instahyre.relevance import JobPanel, RelevanceGate
from jobs_auto_apply.salary import salary_skip_reason

ROOT = Path(__file__).resolve().parents[1]


class SalaryGateTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        self.config.application.skip_ineligible_salary = True
        self.config.application.min_inr_salary_lpa = 30

    def test_naukri_card_salary_below_minimum_is_skipped(self):
        for card in ("15-25 Lacs PA", "₹ 20-27.5 Lacs P.A.", "50,000-2.5 Lacs PA"):
            with self.subTest(card):
                reason = salary_skip_reason(self.config, meta={"salary": card})
                self.assertIn("30L", reason or "")

    def test_naukri_card_salary_reaching_minimum_or_unknown_is_kept(self):
        for card in ("25-35 Lacs PA", "90 Lacs-1.25 Cr PA", "Not disclosed", ""):
            with self.subTest(card):
                self.assertIsNone(salary_skip_reason(self.config, meta={"salary": card}))

    def test_weekday_pay_line_outside_jd_is_skipped(self):
        # Weekday's pay line sits outside the scraped JD; the caller joins the page text onto it.
        jd = "Founding engineer role building agents. " * 5
        self.assertIsNone(salary_skip_reason(self.config, meta={}, jd=jd))
        self.assertIn("30L", salary_skip_reason(self.config, meta={}, jd=jd + "\n8-12 LPA") or "")

    def test_weekday_expected_salary_line_is_not_job_pay(self):
        from jobs_auto_apply.weekday import pay_lines

        page = "SALARY\n₹8 - 12 LPA\nExpected 45 LPA · Job up to 12 LPA\nAbout the role"
        self.assertIn("30L", salary_skip_reason(self.config, meta={}, jd=pay_lines(page)) or "")

    def test_salary_in_job_description_below_minimum_is_skipped(self):
        self.assertIsNotNone(salary_skip_reason(self.config, meta={}, jd="Salary: ₹15L - ₹20L per annum"))

    def test_flag_off_and_user_approved_jobs_are_kept(self):
        meta = {"salary": "15-25 Lacs PA"}
        self.assertIsNone(salary_skip_reason(self.config, meta={**meta, "approved": True}))
        self.config.application.skip_ineligible_salary = False
        self.assertIsNone(salary_skip_reason(self.config, meta=meta))

    def test_instahyre_gate_skips_low_salary(self):
        panel = JobPanel(title="Backend Developer", company="Acme", jd="CTC: ₹12L - ₹18L")
        self.assertIn("30L", RelevanceGate(self.config).skip_reason(panel) or "")


if __name__ == "__main__":
    unittest.main()
