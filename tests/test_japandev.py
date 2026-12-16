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

        self.verdicts = {"abc": None}
        self.wanted = True
        for name, fake in (
            ("check_fit", lambda _c, _jobs: self.verdicts),
            ("title_wanted", lambda _c, _title: self.wanted),
            ("remember", lambda *_a: None),
        ):
            p = patch.object(japandev, name, fake, create=True)
            p.start()
            self.addCleanup(p.stop)

    def data(self, **fields):
        return japandev.job_data(page_html(**fields), URL)

    async def test_irrelevant_job_is_neither_applied_nor_listed(self):
        lever = AsyncMock(return_value=True)
        for wanted, verdicts in ((False, {"abc": None}), (True, {"abc": "only a partial match"}), (True, {})):
            self.wanted, self.verdicts = wanted, verdicts
            for data in (self.data(application_url=LEVER), self.data(application_email="acme@japan-dev.com")):
                with patch.dict(japandev.APPLY, {"lever": lever}):
                    self.assertIsNone(await japandev.apply(None, self.job, self.config, data, "the JD"))
        lever.assert_not_awaited()
        self.assertEqual(load_manual(self.config.base_dir), {})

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


class ChooseJobsTest(unittest.IsolatedAsyncioTestCase):
    """Local gates first, then one Claude call per batch; apply does not judge a batched job again."""

    async def choose(self, jobs, *, wanted=lambda t: True, similarity="", batch=20):
        pages = {job.url: page_html(slug=job.url.rsplit("/", 1)[-1], title=f"{job.job_id} Engineer") for job in jobs}
        page = SimpleNamespace(url="")

        async def goto(pg, url):
            pg.url = url

        page.content = AsyncMock(side_effect=lambda: pages[page.url])
        calls = []

        def check(_config, batch_jobs):
            calls.append([j.job_id for j in batch_jobs])
            return {
                j.job_id: ("Claude fit check: only a weak match" if j.job_id == "weak" else None) for j in batch_jobs
            }

        config = SimpleNamespace(ats=SimpleNamespace(claude_fit_check=True, fit_check_batch_size=batch))
        remembered = []
        with (
            patch("jobs_auto_apply.page_load.goto_settled", goto),
            patch("jobs_auto_apply.jd.extract_job_description", AsyncMock(return_value="the JD")),
            patch("jobs_auto_apply.jd_match.jd_skip_reason", lambda *_a, **_k: similarity),
            patch("jobs_auto_apply.salary.salary_skip_reason", lambda *_a, **_k: ""),
            patch("jobs_auto_apply.skip_ledger.unknown_only", lambda _c, js: js),
            patch.object(japandev, "title_wanted", lambda _c, t: wanted(t)),
            patch.object(japandev, "check_fit", check),
            patch.object(japandev, "remember", lambda _c, job, reason: remembered.append((job.job_id, reason))),
        ):
            kept = await japandev.choose_jobs(page, config, jobs)
        return kept, calls, remembered

    def jobs(self, *ids):
        return [JobListing(job_id=i, title="slug", company="Acme", url=f"{URL}-{i}", source="japandev") for i in ids]

    async def test_batches_and_drops_claude_misfits(self):
        kept, calls, remembered = await self.choose(self.jobs("a", "weak", "b", "c"), batch=3)
        self.assertEqual(calls, [["a", "weak", "b"], ["c"]])
        self.assertEqual([j.job_id for j in kept], ["a", "b", "c"])
        self.assertEqual(kept[0].title, "a Engineer")  # the job data's title, not the slug
        self.assertTrue(kept[0].meta["fit_checked"])
        self.assertEqual(kept[0].meta["jd"], "the JD")
        self.assertEqual(remembered, [("weak", "Claude fit check: only a weak match")])

    async def test_title_and_similarity_gates_run_before_claude(self):
        kept, calls, _ = await self.choose(self.jobs("a", "b"), wanted=lambda t: t.startswith("a"))
        self.assertEqual(calls, [["a"]])
        kept, calls, remembered = await self.choose(self.jobs("a"), similarity="JD match 0.40 below 0.65")
        self.assertEqual((kept, calls), ([], []))
        self.assertEqual(remembered, [("a", "JD match 0.40 below 0.65")])

    async def test_batched_job_is_not_judged_again_at_apply(self):
        job = self.jobs("a")[0]
        job.meta["fit_checked"] = True
        with patch.object(japandev, "check_fit", side_effect=AssertionError("judged twice")):
            self.assertTrue(await japandev.relevant(SimpleNamespace(), job, "the JD"))


if __name__ == "__main__":
    unittest.main()
