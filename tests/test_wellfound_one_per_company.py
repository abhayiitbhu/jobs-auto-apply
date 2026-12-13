import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jobs_auto_apply.utils import JobListing
from jobs_auto_apply.wellfound.pipeline import _best_per_company


def _job(job_id, company):
    return JobListing(job_id=job_id, title=job_id, company=company, url="u", source="wellfound")


class WellfoundBestPerCompanyTest(unittest.IsolatedAsyncioTestCase):
    async def test_reads_only_contested_companies_and_drops_gated_roles(self):
        jobs = [_job("solo", "Ello"), _job("weak", "Zip"), _job("good", "Zip")]
        opened = []

        async def enrich(_page, _config, job, *, with_cover_letter):
            opened.append(job.job_id)

        context = SimpleNamespace(new_page=AsyncMock())
        config = SimpleNamespace(application=SimpleNamespace(enrich_workers=2))
        with (
            patch("jobs_auto_apply.wellfound.pipeline.enrich_job_for_review", enrich),
            patch(
                "jobs_auto_apply.wellfound.pipeline.jd_skip_reason",
                lambda _c, title, _jd, **_k: "low" if title == "weak" else None,
            ),
            patch("jobs_auto_apply.wellfound.pipeline.best_new_per_company", lambda _c, found: found),
        ):
            picked = await _best_per_company(context, config, jobs)

        self.assertEqual(sorted(opened), ["good", "weak"])
        self.assertEqual([j.job_id for j in picked], ["solo", "good"])


if __name__ == "__main__":
    unittest.main()
