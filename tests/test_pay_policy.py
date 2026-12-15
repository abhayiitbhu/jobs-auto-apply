import unittest
from pathlib import Path
from types import SimpleNamespace

from jobs_auto_apply.config import load_config
from jobs_auto_apply.pay_policy import ats_salary_answer, expected_lpa_for_job
from jobs_auto_apply.salary import job_country, parse_salary_ranges, salary_skip_reason

ROOT = Path(__file__).resolve().parents[1]


def _job(salary="", location="", remote=False, jd=""):
    meta = {"location": location, "remote": remote}
    if salary:
        meta["listed_salary"] = salary
    return SimpleNamespace(title="Backend Engineer", company="Acme", description=jd, meta=meta)


class ForeignSalaryParsingTest(unittest.TestCase):
    def _one(self, text):
        ranges = [r for r in parse_salary_ranges(text) if r.currency != "INR"]
        self.assertEqual(len(ranges), 1, ranges)
        return ranges[0]

    def test_k_range_with_en_dash(self):
        r = self._one("$150K – $200K")
        self.assertEqual((r.currency, r.min_value, r.max_value, r.period), ("USD", 150_000, 200_000, "year"))

    def test_full_numbers(self):
        r = self._one("$150,000 - $180,000 per year")
        self.assertEqual((r.min_value, r.max_value), (150_000, 180_000))

    def test_currency_code_prefix(self):
        r = self._one("Salary: USD 120k")
        self.assertEqual((r.currency, r.max_value), ("USD", 120_000))

    def test_k_only_on_upper_bound(self):
        r = self._one("$120-150k")
        self.assertEqual((r.min_value, r.max_value), (120_000, 150_000))

    def test_hourly_is_annualised(self):
        r = self._one("$35 - $50 per hour")
        self.assertEqual((r.period, r.min_value, r.max_value), ("hour", 70_000, 100_000))
        self.assertEqual(self._one("$40/hr").max_value, 80_000)

    def test_monthly_is_annualised(self):
        r = self._one("SGD 8,000 per month")
        self.assertEqual((r.currency, r.period, r.max_value), ("SGD", "month", 96_000))

    def test_euro_and_pound(self):
        self.assertEqual(self._one("€60k–€75k").currency, "EUR")
        self.assertEqual(self._one("£50,000 - £70,000").currency, "GBP")

    def test_trailing_code_overrides_dollar(self):
        self.assertEqual(self._one("$90k - $110k CAD").currency, "CAD")

    def test_funding_amounts_are_not_salaries(self):
        self.assertEqual(parse_salary_ranges("We raised $5M seed from top VCs"), [])
        self.assertEqual(parse_salary_ranges("Backed by $20 million in funding"), [])


class JobCountryTest(unittest.TestCase):
    def test_cities_and_countries(self):
        self.assertEqual(job_country("London, UK"), "GB")
        self.assertEqual(job_country("San Francisco, CA"), "US")
        self.assertEqual(job_country("Bengaluru, India"), "IN")
        self.assertEqual(job_country("Berlin"), "DE")
        self.assertEqual(job_country("Remote"), "")


class ForeignSalaryGateTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        self.config.application.skip_ineligible_salary = True
        self.config.application.min_inr_salary_lpa = 30

    def _skip(self, salary, location="", remote=False):
        return salary_skip_reason(self.config, meta={"listed_salary": salary, "location": location, "remote": remote})

    def test_remote_dollar_job_below_floor_is_skipped(self):
        self.assertIsNotNone(self._skip("$30k – $38k", remote=True))
        self.assertIsNone(self._skip("$35k – $45k", remote=True))

    def test_remote_hourly_job_uses_annual_floor(self):
        self.assertIsNotNone(self._skip("$15 - $18 per hour", remote=True))
        self.assertIsNone(self._skip("$18 - $25 per hour", remote=True))

    def test_onsite_abroad_uses_country_visa_floor(self):
        self.assertIsNotNone(self._skip("£35,000 - £40,000", location="London, UK"))
        self.assertIsNone(self._skip("£40,000 - £45,000", location="London, UK"))

    def test_unknown_location_uses_remote_floor_after_conversion(self):
        # €40k at 92/85 is about $43k: above the $40k floor. €35k is about $38k: below it.
        self.assertIsNone(self._skip("€35k – €40k"))
        self.assertIsNotNone(self._skip("€30k – €35k"))

    def test_foreign_currency_job_located_in_india_uses_remote_floor(self):
        self.assertIsNotNone(self._skip("$20k – $30k", location="Bengaluru, India"))


class ExpectedPayAnswerTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        self.config.application.min_inr_salary_lpa = 30
        self.config.compensation.expected_ctc_lpa = 36

    def test_india_range_midpoint(self):
        self.assertEqual(expected_lpa_for_job(self.config, _job("₹25L – ₹40L")), 32.5)
        self.assertEqual(expected_lpa_for_job(self.config, _job("₹30L – ₹35L")), 32.5)

    def test_india_midpoint_below_floor_answers_floor(self):
        self.assertEqual(expected_lpa_for_job(self.config, _job("₹20L – ₹31L")), 30)

    def test_india_without_range_has_no_job_answer(self):
        self.assertIsNone(expected_lpa_for_job(self.config, _job()))
        self.assertIsNone(expected_lpa_for_job(self.config, _job("$60k – $80k", remote=True)))

    def test_remote_range_midpoint(self):
        got = ats_salary_answer(self.config, _job("$60k – $80k", remote=True), "Expected salary")
        self.assertEqual(got, "USD 70,000 per year, negotiable")

    def test_remote_midpoint_below_floor_answers_floor(self):
        got = ats_salary_answer(self.config, _job("$30k – $50k", remote=True), "Salary expectations")
        self.assertEqual(got, "USD 40,000 per year, negotiable")

    def test_remote_without_range_answers_expected_band(self):
        got = ats_salary_answer(self.config, _job(location="Remote", remote=True), "Desired pay")
        self.assertEqual(got, "USD 45,000–55,000 per year, negotiable")

    def test_answer_in_currency_the_question_asks_for(self):
        got = ats_salary_answer(self.config, _job(location="Remote", remote=True), "Expected salary (EUR)")
        self.assertEqual(got, "EUR 42,000–51,000 per year, negotiable")

    def test_hourly_range_answers_hourly(self):
        got = ats_salary_answer(self.config, _job("$20 - $30 per hour", remote=True), "Expected rate")
        self.assertEqual(got, "USD 25 per hour, negotiable")

    def test_hourly_question_without_range(self):
        got = ats_salary_answer(self.config, _job(remote=True), "What is your expected hourly rate?")
        self.assertEqual(got, "USD 25 per hour, negotiable")

    def test_fixed_expected_salary_never_answers_current_pay(self):
        self.config.ats.expected_salary = "USD 70,000 per year"
        job = _job(location="Remote", remote=True)
        self.assertIsNone(ats_salary_answer(self.config, job, "Current salary"))
        self.assertEqual(ats_salary_answer(self.config, job, "Expected salary"), "USD 70,000 per year")

    def test_abroad_range_midpoint(self):
        got = ats_salary_answer(self.config, _job("£50,000 - £70,000", location="London, UK"), "Expected salary")
        self.assertEqual(got, "GBP 60,000 per year, negotiable")

    def test_abroad_without_range_answers_scaled_market_pay(self):
        for location, want in {
            "San Francisco, CA": "USD 181,000",  # capped: 1.18x the US median is above same-lifestyle pay
            "London, UK": "GBP 112,000",
            "Berlin": "EUR 103,000",
            "Tokyo, Japan": "JPY 10,208,000",
        }.items():
            got = ats_salary_answer(self.config, _job(location=location), "Expected salary")
            self.assertEqual(got, f"{want} per year, negotiable")

    def test_abroad_expected_pay_never_below_country_floor(self):
        self.config.compensation.expected_ctc_lpa = 10
        got = ats_salary_answer(self.config, _job(location="London, UK"), "Expected salary")
        self.assertEqual(got, "GBP 41,700 per year, negotiable")

    def test_abroad_without_expected_ctc_answers_country_floor(self):
        self.config.compensation.expected_ctc_lpa = 0
        got = ats_salary_answer(self.config, _job(location="London, UK"), "Expected salary")
        self.assertEqual(got, "GBP 41,700 per year, negotiable")

    def test_numeric_field_gets_digits(self):
        got = ats_salary_answer(self.config, _job("$60k – $80k", remote=True), "Expected salary", {"type": "number"})
        self.assertEqual(got, "70000")

    def test_current_salary_is_not_disclosed_to_foreign_employers(self):
        self.assertIsNone(ats_salary_answer(self.config, _job(remote=True), "Current salary"))

    def test_ats_job_in_india_answers_lakhs(self):
        got = ats_salary_answer(self.config, _job(location="Bengaluru, India"), "Expected salary")
        self.assertEqual(got, "36 LPA, negotiable")


class IndianCtcAnswerTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        self.config.application.min_inr_salary_lpa = 30
        self.config.compensation.current_fixed_lpa = 30

    def test_expected_ctc_uses_posted_range(self):
        from jobs_auto_apply.pay_policy import indian_ctc_answer

        self.assertEqual(indian_ctc_answer(self.config, _job("₹25L – ₹40L"), "Expected CTC (in lakhs)"), "32.5")

    def test_no_range_or_other_questions_use_usual_pipeline(self):
        from jobs_auto_apply.pay_policy import indian_ctc_answer

        self.assertIsNone(indian_ctc_answer(self.config, _job(), "Expected CTC (in lakhs)"))
        self.assertIsNone(indian_ctc_answer(self.config, _job("₹25L – ₹40L"), "Current CTC (in lakhs)"))
        self.assertIsNone(indian_ctc_answer(self.config, _job("₹25L – ₹40L"), "Notice period"))

    def test_current_fixed_ctc(self):
        from jobs_auto_apply.pay_policy import indian_ctc_answer

        self.assertEqual(indian_ctc_answer(self.config, _job(), "Current fixed CTC"), "30")

    def test_resolver_answers_from_posted_range_before_saved_answers(self):
        import asyncio
        import tempfile
        from unittest.mock import patch

        from jobs_auto_apply.answers.resolve import resolve_question_answers

        with tempfile.TemporaryDirectory() as tmp:
            self.config.base_dir = Path(tmp)
            with (
                patch("jobs_auto_apply.answers.resolve.get_saved_answer", return_value="36"),
                patch("jobs_auto_apply.answers.resolve.draft_answers_for_fields", return_value={}),
            ):
                got = asyncio.run(
                    resolve_question_answers(
                        self.config,
                        _job("₹25L – ₹40L"),
                        "",
                        [{"label": "Expected CTC (in lakhs)", "kind": "text"}],
                        interactive=False,
                        confirm_new=False,
                    )
                )
        self.assertEqual(got["Expected CTC (in lakhs)"], "32.5")


class FixedCtcAnswerTest(unittest.TestCase):
    def test_current_fixed_ctc_answers_fixed_pay(self):
        from jobs_auto_apply.answers.config_answers import compensation_answer

        config = load_config(ROOT / "config.example.yaml")
        config.compensation.current_ctc_lpa = 38
        config.compensation.current_fixed_lpa = 30
        self.assertEqual(compensation_answer(config, "Current fixed CTC (in lakhs)"), "30")
        self.assertEqual(compensation_answer(config, "Current CTC (in lakhs)"), "38")


if __name__ == "__main__":
    unittest.main()


def test_fixed_plus_variable_label_is_total_ctc():
    from jobs_auto_apply.pay_policy import asks_fixed_only

    assert asks_fixed_only("Current fixed CTC (LPA)")
    assert not asks_fixed_only("Current CTC (Fixed + Variable) in LPA")
    assert not asks_fixed_only("Total fixed and variable pay")


def test_perk_amounts_are_not_salary():
    from jobs_auto_apply.salary import parse_salary_ranges

    for text in ("$1,500 learning budget", "$500/month wellness stipend", "$1,000 home-office stipend", "$45"):
        assert parse_salary_ranges(text) == [], text
    assert parse_salary_ranges("$150k base salary plus bonus")[0].min_value == 150000
    assert parse_salary_ranges("$120,000")[0].min_value == 120000
