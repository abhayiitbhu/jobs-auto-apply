"""Regressions for defects found in code review."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, company_budget, llm_answers  # noqa: F401  (import order avoids a cycle)
from jobs_auto_apply.ats import hn_email
from jobs_auto_apply.ats.answers import is_demographic, work_auth_answer
from jobs_auto_apply.ats.manual import add_manual
from jobs_auto_apply.config import load_config
from jobs_auto_apply.jd_match import sponsorship_signal
from jobs_auto_apply.job_selection import pick_best_per_company
from jobs_auto_apply.pay_policy import ats_salary_answer, expected_lpa_for_job
from jobs_auto_apply.salary import is_salary_eligible, parse_salary_ranges
from jobs_auto_apply.utils import JobListing, save_applied_job

ROOT = Path(__file__).resolve().parents[1]


def _config():
    config = load_config(ROOT / "config.example.yaml")
    config.base_dir = Path(tempfile.mkdtemp())
    (config.base_dir / "data").mkdir()
    return config


def _job(jd="", company="Acme", title="Backend Engineer", job_id="1", source="ats", **meta):
    return JobListing(
        job_id=job_id, title=title, company=company, url="u", source=source, description=jd, meta=dict(meta)
    )


class PerkIsNotPayTest(unittest.TestCase):
    def test_insurance_cover_before_ctc(self):
        job = _job("Perks: health insurance cover of ₹5L. CTC: 25-35 LPA")
        self.assertEqual(expected_lpa_for_job(_config(), job), 30.0)

    def test_joining_bonus_before_salary(self):
        job = _job("Joining bonus ₹2L. Salary ₹30L - ₹45L")
        self.assertEqual(expected_lpa_for_job(_config(), job), 37.5)

    def test_insurance_alone_is_no_posted_pay(self):
        self.assertIsNone(expected_lpa_for_job(_config(), _job("We give ₹5L health insurance.")))


class SponsorshipRefusalTest(unittest.TestCase):
    def test_refusals(self):
        for jd in (
            "We are not able to offer visa sponsorship.",
            "Unable to provide visa sponsorship for this role.",
            "Visa sponsorship is not provided.",
            "Visa sponsorship is not offered.",
            "This role is not eligible for visa sponsorship.",
        ):
            with self.subTest(jd=jd):
                self.assertEqual(sponsorship_signal(jd), "none")

    def test_bare_mention_is_not_an_offer(self):
        self.assertIsNone(sponsorship_signal("Questions about visa sponsorship go to HR."))

    def test_offers_still_read(self):
        for jd in ("We offer visa sponsorship.", "Visa sponsorship is provided.", "Visa sponsorship: yes"):
            with self.subTest(jd=jd):
                self.assertEqual(sponsorship_signal(jd), "offered")


class WorkForUsTest(unittest.TestCase):
    def test_us_the_pronoun_is_not_the_country(self):
        label = "Are you legally authorized to work for us?"
        self.assertEqual(work_auth_answer(label, "Remote - India", ["India"]), "Yes")
        sponsor = "Will you require visa sponsorship to work for us?"
        self.assertEqual(work_auth_answer(sponsor, "Remote - India", ["India"]), "No")

    def test_us_the_country_still_read(self):
        for label in ("Are you authorized to work in the US?", "Are you authorized to work in the us?"):
            with self.subTest(label=label):
                self.assertEqual(work_auth_answer(label, "Remote", ["India"]), "No")


class RevenueIsNotPayTest(unittest.TestCase):
    def test_revenue_and_savings(self):
        for jd in (
            "We're at $30k MRR and looking for a backend engineer",
            "You will save $25,000 per year for each customer",
            "Our tool saves teams up to $20,000 a year",
            "Passed $30,000 ARR last month",
        ):
            with self.subTest(jd=jd):
                self.assertEqual(parse_salary_ranges(jd), [])
                self.assertTrue(is_salary_eligible(jd)[0])

    def test_low_salary_still_read(self):
        self.assertFalse(is_salary_eligible("Salary: $30k per year")[0])


class StuckAfterCyclesTest(unittest.TestCase):
    def test_retries_in_one_cycle_count_once(self):
        from jobs_auto_apply.run_issues import clear_run_issues
        from jobs_auto_apply.technical_failures import record_technical_failure, stuck_job_keys

        base = Path(tempfile.mkdtemp())

        def fail():
            record_technical_failure(base, job_key="hirist:1", source="hirist", title="t", reason="r")

        clear_run_issues(["hirist"])
        fail()
        fail()
        fail()
        self.assertEqual(stuck_job_keys(base), set())
        clear_run_issues(["hirist"])
        fail()
        self.assertEqual(stuck_job_keys(base), {"hirist:1"})


class HnEmailRespectsCompanyRulesTest(unittest.TestCase):
    def setUp(self):
        company_budget._inflight.clear()
        self.config = _config()
        (self.config.base_dir / "profile").mkdir(exist_ok=True)
        (self.config.base_dir / "profile" / "resume_facts.yaml").write_text("name: A B\n")
        self.config.resume.path = "data/resume.pdf"
        self.config.resume_path.write_bytes(b"%PDF-1.4 test")
        self.config.application.dry_run = False
        self.config.ats.claude_fit_check = False  # never call the real claude command
        self.config.ats.gmail_app_password = "abcd efgh ijkl mnop"
        self.sent = []
        for target, name, value in (
            (hn_email, "_post_text", lambda _id: ""),
            (hn_email, "_send", lambda _c, pw, msg: self.sent.append(msg)),
            (llm_answers, "generate_hn_email_llm", lambda *a, **k: "Hi,\n\nI'd like to apply."),
        ):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def _lead(self, post_id, company):
        add_manual(
            self.config.base_dir,
            key=f"hn:{post_id}",
            url="https://news.ycombinator.com/item",
            title=f"{company} | Backend Engineer | REMOTE",
            company=company,
            reason="HN post, no ATS link",
            source="hn",
            note=f"Email: jobs@{post_id}.io",
        )

    def test_skip_list_company_is_never_emailed(self):
        self.config.profile.skip_companies = ["Acme"]
        self._lead("1", "Acme")
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(self.sent, [])

    def test_company_already_applied_is_not_emailed_again(self):
        self.config.application.one_job_per_company = True
        save_applied_job(
            self.config.applied_jobs_path, "hn:0", {"source": "hn", "company": "Acme", "title": "Data Engineer"}
        )
        self._lead("1", "Acme")
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)

    def test_two_posts_of_one_company_get_one_email(self):
        self.config.application.one_job_per_company = True
        self._lead("1", "Acme")
        self._lead("2", "Acme")
        self.assertEqual(hn_email.send_hn_emails(self.config), 1)

    def test_spent_company_budget_blocks_the_email(self):
        self.config.application.company_max_per_day = 1
        save_applied_job(
            self.config.applied_jobs_path, "naukri:9", {"source": "naukri", "company": "Acme", "title": "SRE"}
        )
        self._lead("1", "Acme")
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)


class NumericSalaryInputTest(unittest.TestCase):
    def test_foreign_band_is_digits_only(self):
        answer = ats_salary_answer(_config(), _job(location="Remote"), "Desired salary", {"numeric": True})
        self.assertTrue(answer.isdigit(), answer)

    def test_configured_text_is_reduced_to_its_number(self):
        config = _config()
        config.ats.expected_salary = "USD 70,000 per year, flexible"
        job = _job(location="Remote")
        self.assertEqual(ats_salary_answer(config, job, "Desired salary", {"numeric": True}), "70000")
        self.assertEqual(ats_salary_answer(config, job, "Desired salary", {}), config.ats.expected_salary)


class ShadowAnswerKeepsReviewFlagTest(unittest.TestCase):
    def test_reviewed_answer_stays_reviewed_under_its_own_wording(self):
        from jobs_auto_apply.answers.memory_store import load_memory, memory_key, question_key, save_answer

        base = Path(tempfile.mkdtemp())
        (base / "data").mkdir()
        question = "How many years of experience do you have with Python?"
        save_answer(base, question, "5", reviewed=True, source="manual")
        self.assertNotEqual(memory_key(question), question_key(question))
        self.assertTrue(load_memory(base)["question_answers"][question_key(question)].get("reviewed"))


class WellfoundPipelineBudgetTest(unittest.TestCase):
    def setUp(self):
        company_budget._inflight.clear()
        self.config = _config()
        self.config.application.company_max_per_day = 1

    def test_spent_budget_skips_the_job(self):
        from jobs_auto_apply.wellfound.pipeline import _within_budget

        save_applied_job(
            self.config.applied_jobs_path, "naukri:9", {"source": "naukri", "company": "Acme", "title": "SRE"}
        )
        calls = []

        async def run():
            calls.append(1)
            return True

        self.assertIsNone(asyncio.run(_within_budget(self.config, _job(source="wellfound"), run)))
        self.assertEqual(calls, [])

    def test_claim_is_released_after_the_job(self):
        from jobs_auto_apply.wellfound.pipeline import _within_budget

        async def run():
            return False

        self.assertIs(asyncio.run(_within_budget(self.config, _job(source="wellfound"), run)), False)
        self.assertEqual(company_budget._inflight, [])


class ApprovedJobsStayEligibleTest(unittest.TestCase):
    def test_location_blocked_job_is_dropped_without_company_limit(self):
        config = _config()
        ok = _job(job_id="1", source="naukri")
        blocked = _job(job_id="2", source="naukri", eligible_to_apply=False, location_blocked=True)
        profile = patch("jobs_auto_apply.job_selection._profile_component", return_value=(0.5, "profile"))
        facts = patch("jobs_auto_apply.job_selection.load_resume_facts", return_value=SimpleNamespace())
        with profile, facts:
            winners, skipped = pick_best_per_company(config, [ok, blocked], one_per_company=False)
        self.assertEqual([j.job_id for j in winners], ["1"])
        self.assertEqual([j.job_id for j, _, _ in skipped], ["2"])


class PolishCleansItsRewriteTest(unittest.TestCase):
    def _polish(self, text, reply, **kwargs):
        model = SimpleNamespace(invoke=lambda _messages: SimpleNamespace(content=reply))
        config = SimpleNamespace(llm=SimpleNamespace(max_concurrency=1))
        return llm_answers.polish(model, config, text, **kwargs)

    def test_preamble_emoji_and_bullets_are_removed(self):
        out = self._polish("I am passionate about Kafka.", "Here's the rewritten version:\n\n- I like Kafka. 🚀")
        self.assertEqual(out, "I like Kafka.")

    def test_company_name_is_not_treated_as_a_stock_phrase(self):
        text = "I want to work at Dynamic Yield."
        self.assertEqual(self._polish(text, "changed", company="Dynamic Yield"), text)


class DemographicWordBoundaryTest(unittest.TestCase):
    def test_technical_questions_are_not_demographic(self):
        for label in (
            "Describe your experience with distributed traces (OpenTelemetry)",
            "How do you handle traceability?",
            "Do you embrace code review?",
            "How have you debugged a race condition?",
        ):
            with self.subTest(label=label):
                self.assertFalse(is_demographic(label))

    def test_demographic_questions_still_are(self):
        for label in ("Race", "Race/Ethnicity", "Gender identity", "Disability status", "Veteran status"):
            with self.subTest(label=label):
                self.assertTrue(is_demographic(label))


if __name__ == "__main__":
    unittest.main()
