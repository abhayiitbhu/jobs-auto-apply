import unittest

from jobs_auto_apply.salary import extract_salary_from_text, job_eligibility, parse_salary_ranges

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


class RupeeWordBoundaryTest(unittest.TestCase):
    """ "rs" at the end of a word ("years 2", "customers 1") is not a rupee sign."""

    def test_words_ending_in_rs_are_not_rupees(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        for text in (
            "Minimum 8 years 2 of which in Python",
            "Serving 50 customers 1 million users",
            "Experience: 5 Years 4 months",
            "20+ developers 3 teams",
            "Work with partners 2 Leadership roles",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_salary_ranges(text), [])

    def test_real_rupee_figures_still_parse(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        for text, top in (
            ("Rs. 35 L - Rs 45 L", 45.0),
            ("CTC: Rs 40 LPA", 40.0),
            ("RS 25,00,000 - 40,00,000", 40.0),
            ("(Rs 30L-45L)", 45.0),
            ("₹30L-₹45L", 45.0),
        ):
            with self.subTest(text=text):
                self.assertEqual(max(r.max_value for r in parse_salary_ranges(text)), top)


class MonthlyRupeePayTest(unittest.TestCase):
    """A figure is monthly only when the words next to it say so, and then always x12."""

    def _top(self, text):
        from jobs_auto_apply.salary import parse_salary_ranges

        return round(max(r.max_value for r in parse_salary_ranges(text)), 2)

    def test_pm_elsewhere_in_the_jd_is_not_a_monthly_hint(self):
        jd = "Salary ₹7.2L - ₹9.6L. Shift timing 11 AM to 8 PM IST. 2 offsites per month."
        self.assertEqual(self._top(jd), 9.6)
        self.assertFalse(job_eligibility(jd=jd, min_inr_lpa=30)["salary_eligible"])

    def test_monthly_figures_of_a_lakh_or_more_are_annualised(self):
        self.assertEqual(self._top("Stipend ₹3,00,000 per month"), 36.0)
        self.assertEqual(self._top("Salary ₹1,20,000/month"), 14.4)
        self.assertEqual(self._top("Monthly pay: ₹1,50,000"), 18.0)

    def test_annual_rupee_figures_stay_annual(self):
        self.assertEqual(self._top("₹5,00,000 - ₹8,00,000"), 8.0)
        self.assertEqual(self._top("Rs. 12,00,000 per annum"), 12.0)

    def test_range_under_a_lakh_is_monthly(self):
        self.assertEqual(self._top("₹50,000 - ₹1,50,000"), 18.0)
        self.assertEqual(self._top("₹60,000 - ₹1L (monthly)"), 12.0)

    def test_tiny_rupee_amounts_are_not_pay(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        self.assertEqual(parse_salary_ranges("₹500 Amazon voucher"), [])
        self.assertEqual(self._top("₹5 - 8 LPA"), 8.0)


class PayWithoutSymbolTest(unittest.TestCase):
    def test_lpa_and_lakh_ranges_without_rupee_sign(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        for text, top in (
            ("10-15 LPA", 15.0),
            ("CTC: 10 - 15 Lakhs", 15.0),
            ("12 to 18 lacs p.a.", 18.0),
            ("INR 18 LPA", 18.0),
            ("Budget 22 LPA max", 22.0),
        ):
            with self.subTest(text=text):
                self.assertEqual(max(r.max_value for r in parse_salary_ranges(text)), top)

    def test_lakh_counts_that_are_not_pay(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        self.assertEqual(parse_salary_ranges("Used by 1-2 lakh users daily"), [])

    def test_currency_code_after_the_figures(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        [r] = parse_salary_ranges("150k-200k USD")
        self.assertEqual((r.currency, r.min_value, r.max_value), ("USD", 150_000, 200_000))
        [r] = parse_salary_ranges("Salary: $120k-$140k USD")
        self.assertEqual((r.currency, r.max_value), ("USD", 140_000))
        self.assertEqual(parse_salary_ranges("Founded 2024 EUR region"), [])


class ReviewFixesSalaryTest(unittest.TestCase):
    def test_onsite_india_job_paid_in_dollars_uses_inr_threshold(self):
        from jobs_auto_apply.salary import is_salary_eligible

        ok, _ = is_salary_eligible("$30k – $35k", min_inr_lpa=25, location="Bengaluru")
        self.assertTrue(ok)

    def test_bonus_and_relocation_are_not_pay(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        self.assertEqual(parse_salary_ranges("plus a $15,000 annual bonus and $10,000 relocation package"), [])

    def test_bare_rupee_range_after_pay_word_is_lakhs(self):
        from jobs_auto_apply.salary import parse_salary_ranges

        (r,) = parse_salary_ranges("CTC: ₹ 12 - ₹ 18")
        self.assertEqual((r.min_value, r.max_value), (12, 18))


class RupeePerkTest(unittest.TestCase):
    def test_perks_and_company_sums_are_not_pay(self):
        for text in (
            "ESOP worth ₹2.5L",
            "₹5L health insurance",
            "health insurance of ₹5L",
            "₹2.5L learning budget",
            "Raised ₹2.5L",
        ):
            with self.subTest(text):
                self.assertEqual(parse_salary_ranges(text), [])

    def test_pay_next_to_perks_is_kept(self):
        for text, top in (
            ("Salary: ₹25L - ₹35L plus ESOPs", 35.0),
            ("₹30L + bonus", 30.0),
            ("Salary ₹20L and ESOP", 20.0),
            ("CTC ₹1.8L", 1.8),
        ):
            with self.subTest(text):
                self.assertEqual(max(r.max_value for r in parse_salary_ranges(text)), top)
