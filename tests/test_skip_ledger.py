import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from jobs_auto_apply import skip_ledger
from jobs_auto_apply.skip_ledger import remember, remember_skip, rules_fingerprint, skipped_keys, unknown_only

FP = "fp-1"


class SkipLedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.applied = Path(self.tmp.name) / "applied_jobs.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_remembered_skip_is_returned_under_same_rules(self):
        remember_skip(self.applied, "naukri:1", "JD match 0.20 below 0.45", FP)
        self.assertEqual(skipped_keys(self.applied, FP), {"naukri:1"})

    def test_changed_rules_do_not_return_old_skips(self):
        remember_skip(self.applied, "naukri:1", "low", FP)
        self.assertEqual(skipped_keys(self.applied, "other-fp"), set())

    def test_new_write_drops_entries_from_older_rules(self):
        remember_skip(self.applied, "naukri:1", "low", "old-fp")
        remember_skip(self.applied, "naukri:2", "low", FP)
        data = json.loads((self.applied.parent / skip_ledger.LEDGER_NAME).read_text())
        self.assertEqual(set(data["skipped"]), {"naukri:2"})

    def test_expired_skip_is_ignored(self):
        remember_skip(self.applied, "naukri:1", "low", FP)
        path = self.applied.parent / skip_ledger.LEDGER_NAME
        data = json.loads(path.read_text())
        old = datetime.now(timezone.utc) - timedelta(days=skip_ledger.TTL_DAYS + 1)
        data["skipped"]["naukri:1"]["at"] = old.isoformat()
        path.write_text(json.dumps(data))
        self.assertEqual(skipped_keys(self.applied, FP), set())

    def test_missing_or_corrupt_ledger_is_empty(self):
        self.assertEqual(skipped_keys(self.applied, FP), set())
        (self.applied.parent / skip_ledger.LEDGER_NAME).write_text("{not json")
        self.assertEqual(skipped_keys(self.applied, FP), set())

    def test_fingerprint_changes_with_jd_cutoff(self):
        config = SimpleNamespace(
            profile=SimpleNamespace(skip_role_keywords=["data"]),
            compensation=None,
            application=SimpleNamespace(min_jd_score=0.45, skip_ineligible_salary=True, skip_location_blocked=True),
            resume_path=Path(self.tmp.name) / "missing.pdf",
        )
        before = rules_fingerprint(config)
        config.application.min_jd_score = 0.65
        self.assertNotEqual(before, rules_fingerprint(config))

    def test_unknown_only_drops_rejected_but_keeps_approved(self):
        config = SimpleNamespace(applied_jobs_path=self.applied, resume_path=Path(self.tmp.name) / "none.pdf")

        def job(job_id, **meta):
            return SimpleNamespace(source="yc", job_id=job_id, meta=meta)

        for job_id in ("1", "2"):
            remember(config, job(job_id), "low")
        kept = unknown_only(config, [job("1"), job("2", approved=True), job("3")])
        self.assertEqual([j.job_id for j in kept], ["2", "3"])

    def test_remember_never_raises(self):
        remember(SimpleNamespace(), SimpleNamespace(source="yc", job_id="1", meta={}), "low")


if __name__ == "__main__":
    unittest.main()
