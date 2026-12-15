import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.job_selection import (
    JobFitScore,
    best_new_per_company,
    company_limit_applies,
    load_applied_companies,
)
from jobs_auto_apply.utils import JobListing

HISTORY = [
    {"job_key": "naukri:1", "status": "applied", "source": "naukri", "company": "Acme"},
    {"job_key": "tokyodev:2", "status": "applied", "source": "tokyodev", "company": "Money Forward"},
]


def _score(_config, job, **_):
    return JobFitScore(total=1, salary=0, profile=0, eligible=True, reason="")


class CompanyPerPlatformTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "applied_jobs.json"
        self.path.write_text(json.dumps({"applied": [], "history": HISTORY}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_companies_are_counted_per_platform(self):
        self.assertEqual(load_applied_companies(self.path, source="naukri"), {"acme"})
        self.assertEqual(load_applied_companies(self.path, source="tokyodev"), {"moneyforward"})
        self.assertEqual(load_applied_companies(self.path, source="hirist"), set())

    @patch("jobs_auto_apply.job_selection.load_resume_facts", return_value=None)
    @patch("jobs_auto_apply.job_selection.score_job", _score)
    def test_company_applied_on_another_platform_is_still_open(self, *_):
        config = SimpleNamespace(
            application=SimpleNamespace(one_job_per_company=True), applied_jobs_path=self.path, base_dir="."
        )
        on_hirist = JobListing(job_id="h", title="SDE", company="Acme", url="u", source="hirist")
        on_naukri = JobListing(job_id="n", title="SDE", company="Acme", url="u", source="naukri")
        self.assertEqual(best_new_per_company(config, [on_hirist]), [on_hirist])
        self.assertEqual(best_new_per_company(config, [on_naukri]), [])


class CompanyLimitScopeTest(unittest.TestCase):
    def test_big_boards_apply_to_every_role(self):
        config = SimpleNamespace(application=SimpleNamespace(one_job_per_company=True))
        for source in ("naukri", "hirist", "instahyre"):
            self.assertFalse(company_limit_applies(config, source), source)
        for source in ("wellfound", "tokyodev", "cutshort", "ats", "workatastartup"):
            self.assertTrue(company_limit_applies(config, source), source)

    def test_setting_off_turns_it_off_everywhere(self):
        config = SimpleNamespace(application=SimpleNamespace(one_job_per_company=False))
        self.assertFalse(company_limit_applies(config, "wellfound"))


if __name__ == "__main__":
    unittest.main()


class CompanyCapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "applied_jobs.json"
        history = [{"source": "weekday", "company": "Acme", "status": "applied"} for _ in range(5)]
        self.path.write_text(json.dumps({"applied": [], "history": history}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_company_is_open_until_cap(self):
        self.assertEqual(load_applied_companies(self.path, source="weekday", cap=1), {"acme"})
        self.assertEqual(load_applied_companies(self.path, source="weekday", cap=6), set())
        self.assertEqual(load_applied_companies(self.path, source="weekday", cap=5), {"acme"})

    @patch("jobs_auto_apply.job_selection.load_resume_facts", return_value=None)
    @patch("jobs_auto_apply.job_selection.score_job", _score)
    def test_best_new_keeps_up_to_cap_per_company(self, *_):
        config = SimpleNamespace(
            application=SimpleNamespace(one_job_per_company=True, company_max_per_platform=3),
            applied_jobs_path=self.path,
            base_dir=".",
        )
        jobs = [JobListing(job_id=f"j{i}", title="SDE", company="Zed", url="u", source="weekday") for i in range(5)]
        self.assertEqual(len(best_new_per_company(config, jobs)), 3)
