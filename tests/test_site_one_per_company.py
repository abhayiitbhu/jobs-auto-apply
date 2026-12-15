import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.sites.generic import apply_to_site_job
from jobs_auto_apply.sites.registry import SITES
from jobs_auto_apply.utils import JobListing


class _UntouchedPage:
    """Fails the test if the job page is opened at all."""

    def __getattr__(self, name):
        raise AssertionError(f"page.{name} used for a job that should be skipped")


class SiteOnePerCompanyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "applied_jobs.json"
        history = [{"job_key": "tokyodev:a", "status": "applied", "source": "tokyodev", "company": "Money Forward"}]
        path.write_text(json.dumps({"applied": ["tokyodev:a"], "history": history}))
        self.config = SimpleNamespace(
            application=SimpleNamespace(one_job_per_company=True, dry_run=True),
            applied_jobs_path=path,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _job(self, company: str, source: str = "tokyodev") -> JobListing:
        return JobListing(
            job_id="b", title="Engineering Manager", company=company, url="https://x/jobs/b", source=source
        )

    async def test_company_already_applied_to_is_skipped_before_opening_the_job(self):
        job = self._job("Money Forward")
        self.assertIsNone(await apply_to_site_job(_UntouchedPage(), None, job, self.config, SITES["tokyodev"]))

    async def test_company_applied_on_another_platform_is_still_open(self):
        job = self._job("Money Forward", source="japandev")
        with self.assertRaises(AssertionError):  # it goes on to open the job page
            await apply_to_site_job(_UntouchedPage(), None, job, self.config, SITES["japandev"])

    async def test_board_name_placeholder_is_not_one_employer(self):
        # Japan Dev cards name no employer, so every job carries the board's own name.
        self.config.application.dry_run = True
        history_path = Path(self.config.applied_jobs_path)
        data = json.loads(history_path.read_text())
        data["history"].append(
            {"job_key": "japandev:c", "status": "applied", "source": "japandev", "company": "Japan Dev"}
        )
        history_path.write_text(json.dumps(data))
        job = self._job("Japan Dev", source="japandev")
        with self.assertRaises(AssertionError):  # it goes on to open the job page
            await apply_to_site_job(_UntouchedPage(), None, job, self.config, SITES["japandev"])

    async def test_setting_off_applies_to_every_role(self):
        self.config.application.one_job_per_company = False
        with self.assertRaises(AssertionError):
            await apply_to_site_job(_UntouchedPage(), None, self._job("Money Forward"), self.config, SITES["tokyodev"])


if __name__ == "__main__":
    unittest.main()
