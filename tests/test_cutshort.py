import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jobs_auto_apply.cutshort import api_url, apply_to_job, listing_from_result

RESULT = {
    "_id": "abc123",
    "headline": "Senior Backend Engineer",
    "company": "Cutshort Lightning",
    "companyDetails": {"name": "A fintech"},
    "publicUrl": "https://cutshort.io/job/Senior-Backend-Engineer-x1",
    "comment": "About the role: Python",
    "salaryRangeText": "Upto ₹25L / yr",
    "expRange": {"min": 3, "max": 7},
    "matchPreferences": {"mandatoryTests": []},
}


def _config(years=5):
    return SimpleNamespace(profile=SimpleNamespace(years_experience=years, skip_companies=["Decentro"]))


class CutshortTest(unittest.TestCase):
    def test_api_url_carries_page_filters(self):
        url = api_url("https://cutshort.io/profile/all-jobs?skills=00360&page=9", 2)
        self.assertEqual(url, "https://cutshort.io/findjobs/q?skills=00360&page=2")

    def test_listing(self):
        job = listing_from_result(RESULT, _config())
        self.assertEqual((job.job_id, job.source, job.title), ("abc123", "cutshort", "Senior Backend Engineer"))
        self.assertEqual(job.description, "About the role: Python")
        self.assertEqual(job.meta["listed_salary"], "Upto ₹25L / yr")

    def test_skips_too_senior_tests_and_hidden_client(self):
        self.assertIsNone(listing_from_result(RESULT, _config(years=0.5)))
        tested = {**RESULT, "matchPreferences": {"mandatoryTests": ["000157"]}}
        self.assertIsNone(listing_from_result(tested, _config()))
        client = {**RESULT, "companyDetails": {"name": "Decentro"}}
        self.assertIsNone(listing_from_result(client, _config()))


class CutshortApplyTest(unittest.IsolatedAsyncioTestCase):
    async def test_opens_the_in_app_job_view(self):
        # The public page's button only redirects here; its other "Apply now" buttons are other jobs.
        job = listing_from_result(RESULT, _config())
        config = SimpleNamespace(application=SimpleNamespace(dry_run=True))
        page = SimpleNamespace(get_by_role=lambda *a, **k: SimpleNamespace(first=AsyncMock()))
        with (
            patch("jobs_auto_apply.cutshort.salary_skip_reason", return_value=None),
            patch("jobs_auto_apply.cutshort.jd_skip_reason", return_value=None),
            patch("jobs_auto_apply.cutshort.goto_settled") as goto,
        ):
            await apply_to_job(page, None, job, config)
        goto.assert_awaited_once_with(page, "https://cutshort.io/profile/all-jobs?jobid=abc123")


if __name__ == "__main__":
    unittest.main()
