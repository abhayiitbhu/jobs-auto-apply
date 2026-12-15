import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jobs_auto_apply import japandev
from jobs_auto_apply.ats.manual import load_manual
from jobs_auto_apply.sites import generic
from jobs_auto_apply.utils import JobListing

LEVER = "https://jobs.lever.co/acme/2e942834-6b11-455c-881b-31a4d25ea7e2/apply?source=japan-dev.com"


def page_html(**fields) -> str:
    """A Nuxt payload: one flat array, object values are indexes into it."""
    data = [None]

    def ref(value):
        data.append(value)
        return len(data) - 1

    base = {
        "slug": "acme-backend",
        "application_url": None,
        "application_email": None,
        "japanese_level_enum": "japanese_level_not_required",
        "candidate_location": "candidate_location_anywhere",
        "sponsors_visas": "sponsors_visas_yes",
        "remote_level": "remote_level_partial",
    }
    other = {**base, "slug": "other-job", "application_url": "https://example.com/other"}
    for job in (other, {**base, **fields}):
        data.append({k: ref(v) for k, v in job.items()})
    return f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(data)}</script>'


URL = "https://japan-dev.com/jobs/acme/acme-backend"


class JobDataTest(unittest.TestCase):
    def test_reads_the_job_matching_the_url(self):
        data = japandev.job_data(page_html(application_url=LEVER), URL)
        self.assertEqual(data["application_url"], LEVER)

    def test_page_without_payload_gives_none(self):
        self.assertIsNone(japandev.job_data("<html></html>", URL))


class SkipReasonTest(unittest.TestCase):
    def reason(self, **fields):
        return japandev.skip_reason(japandev.job_data(page_html(**fields), URL))

    def test_open_job_is_kept(self):
        self.assertEqual(self.reason(), "")

    def test_japanese_needed(self):
        for level in ("conversational", "business_level", "fluent"):
            self.assertIn("Japanese", self.reason(japanese_level_enum=f"japanese_level_{level}"))

    def test_residents_only(self):
        self.assertIn("residents", self.reason(candidate_location="candidate_location_japan_only"))

    def test_no_visa_sponsorship(self):
        self.assertIn("visa", self.reason(sponsors_visas="sponsors_visas_no"))

    def test_worldwide_remote_needs_no_visa(self):
        self.assertEqual(
            self.reason(sponsors_visas="sponsors_visas_no", remote_level="remote_level_full_worldwide"), ""
        )


class ApplyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.config = SimpleNamespace(base_dir=base, applied_jobs_path=base / "data" / "applied_jobs.json")
        self.job = JobListing(job_id="abc", title="Backend", company="Acme", url=URL, source="japandev")

    def data(self, **fields):
        return japandev.job_data(page_html(**fields), URL)

    async def test_ats_link_goes_to_the_ats_form(self):
        lever = AsyncMock(return_value=True)
        with patch.dict(japandev.APPLY, {"lever": lever}):
            result = await japandev.apply(None, self.job, self.config, self.data(application_url=LEVER), "the JD")
        self.assertTrue(result)
        sent = lever.await_args.args[1]
        self.assertEqual(sent.url, LEVER)
        self.assertEqual(sent.description, "the JD")
        self.assertEqual(sent.meta["ats_slug"], "acme")
        self.assertEqual(sent.meta["ats_job_id"], "2e942834-6b11-455c-881b-31a4d25ea7e2")
        saved = json.loads(self.config.applied_jobs_path.read_text())["applied"]
        self.assertEqual(saved, ["japandev:abc"])

    async def test_email_job_is_listed_for_hand_apply_not_mailed(self):
        data = self.data(application_email="acme@japan-dev.com")
        self.assertIsNone(await japandev.apply(None, self.job, self.config, data, ""))
        self.assertIn("acme@japan-dev.com", load_manual(self.config.base_dir)["japandev:abc"]["note"])

    async def test_other_site_link_is_listed_for_hand_apply(self):
        data = self.data(application_url="https://hrmos.co/pages/acme/jobs/1")
        self.assertIsNone(await japandev.apply(None, self.job, self.config, data, ""))
        self.assertEqual(load_manual(self.config.base_dir)["japandev:abc"]["url"], "https://hrmos.co/pages/acme/jobs/1")


class RoutingTest(unittest.IsolatedAsyncioTestCase):
    async def run_job(self, **fields):
        page = SimpleNamespace(content=AsyncMock(return_value=page_html(**fields)))
        config = SimpleNamespace(
            application=SimpleNamespace(one_job_per_company=False, dry_run=False),
        )
        job = JobListing(job_id="abc", title="Backend", company="Acme", url=URL, source="japandev")
        with (
            patch.object(generic, "goto_settled", AsyncMock()),
            patch.object(generic, "extract_job_description", AsyncMock(return_value="the JD")),
            patch.object(generic, "jd_skip_reason", return_value=""),
            patch.object(generic, "salary_skip_reason", return_value=""),
            patch.object(generic, "remember") as remember,
            patch.object(generic.japandev, "apply", AsyncMock(return_value=True)) as apply,
        ):
            result = await generic.apply_to_site_job(page, None, job, config, generic.SITES["japandev"])
        return result, apply, remember

    async def test_job_data_replaces_the_on_page_form(self):
        result, apply, _ = await self.run_job(application_url=LEVER)
        self.assertTrue(result)
        self.assertEqual(apply.await_args.args[4], "the JD")

    async def test_ineligible_job_is_skipped_and_remembered(self):
        result, apply, remember = await self.run_job(japanese_level_enum="japanese_level_fluent")
        self.assertIsNone(result)
        apply.assert_not_awaited()
        self.assertEqual(remember.call_args.args[2], "Japanese required")


if __name__ == "__main__":
    unittest.main()
