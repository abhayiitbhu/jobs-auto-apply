import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from jobs_auto_apply import company_budget
from jobs_auto_apply.company_budget import note_applied, release, try_claim


def _config(path: Path, *, window=30, per_window=10, per_day=2):
    app = SimpleNamespace(company_window_days=window, company_max_per_window=per_window, company_max_per_day=per_day)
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

    def _see(self, company, title):
        """A fitting opening that was looked at but not applied to."""
        claim, _ = try_claim(self.config, source="naukri", company=company, title=title)
        if claim:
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

    def test_small_company_gets_one_apply_per_fitting_role_up_to_its_budget(self):
        self._apply("Knowl", "Backend Engineer")
        self._apply("Knowl", "Platform Engineer")  # 2 openings seen: budget 2
        claim, reason = try_claim(self.config, source="naukri", company="Knowl", title="Data Engineer")
        self.assertIsNone(claim)  # 3 openings: budget still 2
        self.assertIn("budget 2", reason)

    def test_big_company_budget_grows_with_openings(self):
        for n in range(24):
            self._see("Deloitte", f"Seen {n}")
        start = datetime.now(timezone.utc) - timedelta(days=10)
        for n in range(6):  # openings 25..30: budget ceil(sqrt(30)) = 6
            self._apply("Deloitte", f"Role {n}", when=start + timedelta(days=n // 2))
        claim, reason = try_claim(self.config, source="naukri", company="Deloitte", title="Role 6")
        self.assertIsNone(claim)
        self.assertIn("budget 6", reason)

    def test_per_day_limit(self):
        for n in range(16):  # many openings, so only the daily limit binds
            self._see("Citi", f"Opening {n}")
        self._apply("Citi", "Opening 0")
        self._apply("Citi", "Opening 1")
        claim, reason = try_claim(self.config, source="naukri", company="Citi", title="Opening 2")
        self.assertIsNone(claim)
        self.assertIn("today", reason)

    def test_applies_older_than_window_do_not_count(self):
        old = datetime.now(timezone.utc) - timedelta(days=40)
        self._apply("Knowl", "Backend Engineer", when=old)
        claim, reason = try_claim(self.config, source="naukri", company="Knowl", title="Backend Engineer")
        self.assertIsNotNone(claim, reason)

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

    def test_no_window_budget_when_zero_but_day_cap_and_role_rule_stay(self):
        self.config = _config(self.path, per_window=0, per_day=3)
        for title in ("Backend Engineer", "Data Engineer", "ML Engineer"):
            self._apply("Knowl", title)
        claim, why = try_claim(self.config, source="hirist", company="Knowl", title="Platform Engineer")
        self.assertIsNone(claim)
        self.assertIn("today", why)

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
