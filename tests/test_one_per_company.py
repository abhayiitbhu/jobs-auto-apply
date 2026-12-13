import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply.job_selection import JobFitScore, best_new_per_company
from jobs_auto_apply.utils import JobListing


def _job(job_id, company, **meta):
    return JobListing(job_id=job_id, title=job_id, company=company, url="u", source="x", meta=meta)


def _config(one=True):
    return SimpleNamespace(application=SimpleNamespace(one_job_per_company=one), applied_jobs_path="x", base_dir=".")


def _score(_config, job, **_):
    return JobFitScore(total=len(job.job_id), salary=0, profile=0, eligible=True, reason="")


@patch("jobs_auto_apply.job_selection.load_resume_facts", return_value=None)
@patch("jobs_auto_apply.job_selection.score_job", _score)
@patch("jobs_auto_apply.job_selection.load_applied_companies", return_value={"done"})
class BestNewPerCompanyTest(unittest.TestCase):
    def test_best_role_and_no_applied_company(self, *_):
        jobs = [_job("a", "Zip"), _job("abc", "Zip"), _job("abcd", "Done")]
        self.assertEqual([j.job_id for j in best_new_per_company(_config(), jobs)], ["abc"])

    def test_agency_posts_group_by_client(self, *_):
        jobs = [_job("a", "Agency", client_name="One"), _job("ab", "Agency", client_name="Two")]
        self.assertEqual(best_new_per_company(_config(), jobs), jobs)

    def test_unknown_company_is_never_grouped(self, *_):
        jobs = [_job("a", "Unknown company"), _job("ab", "Unknown company")]
        self.assertEqual(best_new_per_company(_config(), jobs), jobs)

    def test_off(self, *_):
        jobs = [_job("a", "Done"), _job("ab", "Done")]
        self.assertEqual(best_new_per_company(_config(one=False), jobs), jobs)


if __name__ == "__main__":
    unittest.main()
