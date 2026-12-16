import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from jobs_auto_apply import company_budget
from jobs_auto_apply.company_budget import note_applied, release, try_claim


def _config(path: Path, *, per_day=10):
    app = SimpleNamespace(company_max_per_day=per_day)
    return SimpleNamespace(application=app, applied_jobs_path=path)


class CompanyBudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "applied_jobs.json"
        self.config = _config(self.path)
        company_budget._inflight.clear()

    def tearDown(self):
        company_budget._inflight.clear()
        self.tmp.cleanup()

    def _apply(self, company, title, *, source="naukri", when=None):
        claim, reason = try_claim(self.config, source=source, company=company, title=title)
        self.assertIsNotNone(claim, reason)
        self.n = getattr(self, "n", 0) + 1
        note_applied(self.path, job_key=f"{source}:{self.n}", source=source, company=company, title=title, when=when)
        release(claim)

    def test_same_role_at_same_company_is_applied_once_across_platforms(self):
        self._apply("HCLTech", "Senior Java Developer", source="naukri")
        claim, reason = try_claim(self.config, source="instahyre", company="HCLTech", title="Senior Java Developer")
        self.assertIsNone(claim)
        self.assertIn("role", reason)

    def test_same_role_posted_per_city_counts_as_one(self):
        self._apply("Optum", "Senior Software Engineer (Bengaluru)")
        claim, _ = try_claim(self.config, source="naukri", company="Optum Pvt Ltd", title="Senior Software Engineer")
        self.assertIsNone(claim)

    def test_per_day_limit(self):
        self.config = _config(self.path, per_day=2)
        self._apply("Citi", "Opening 0")
        self._apply("Citi", "Opening 1")
        claim, reason = try_claim(self.config, source="naukri", company="Citi", title="Opening 2")
        self.assertIsNone(claim)
        self.assertIn("today", reason)

    def test_old_applies_still_block_same_role_but_not_new_roles(self):
        old = datetime.now(timezone.utc) - timedelta(days=40)
        self._apply("Knowl", "Backend Engineer", when=old)
        claim, _ = try_claim(self.config, source="naukri", company="Knowl", title="Backend Engineer")
        self.assertIsNone(claim)
        claim, reason = try_claim(self.config, source="naukri", company="Knowl", title="Data Engineer")
        self.assertIsNotNone(claim, reason)

    def test_ten_per_day_for_wellfound_hn_and_ats(self):
        for source in ("wellfound", "hn", "greenhouse"):
            for n in range(10):
                self._apply(f"Co {source}", f"Role {n}", source=source)
            claim, reason = try_claim(self.config, source=source, company=f"Co {source}", title="Role 10")
            self.assertIsNone(claim)
            self.assertIn("today", reason)

    def test_claim_in_flight_counts_until_released(self):
        first, _ = try_claim(self.config, source="naukri", company="Knowl", title="Backend Engineer")
        self.assertIsNotNone(first)
        second, _ = try_claim(self.config, source="hirist", company="Knowl", title="Backend Engineer")
        self.assertIsNone(second)
        release(first)
        third, _ = try_claim(self.config, source="hirist", company="Knowl", title="Backend Engineer")
        self.assertIsNotNone(third)

    def test_unknown_company_is_not_limited(self):
        for _ in range(3):
            self._apply("", "Backend Engineer")

    def test_store_survives_applied_jobs_purge_and_seeds_from_history(self):
        history = [
            {
                "job_key": "naukri:1",
                "status": "applied",
                "source": "naukri",
                "company": "Acme",
                "title": "SDE 2",
                "applied_at": datetime.now(timezone.utc).isoformat(),
            },
            {
                "job_key": "naukri:2",
                "status": "abandoned",
                "source": "naukri",
                "company": "Acme",
                "title": "SDE 3",
                "applied_at": datetime.now(timezone.utc).isoformat(),
            },
        ]
        self.path.write_text(json.dumps({"applied": ["naukri:1"], "history": history}))
        claim, _ = try_claim(self.config, source="hirist", company="Acme", title="SDE 2")
        self.assertIsNone(claim)
        self.path.write_text(json.dumps({"applied": [], "history": []}))  # weekly purge
        claim, _ = try_claim(self.config, source="hirist", company="Acme", title="SDE 2")
        self.assertIsNone(claim)
        claim, reason = try_claim(self.config, source="hirist", company="Acme", title="SDE 3")
        self.assertIsNotNone(claim, reason)


if __name__ == "__main__":
    unittest.main()
