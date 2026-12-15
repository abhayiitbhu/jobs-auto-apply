"""A job that keeps failing for technical reasons is not retried every cycle."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobs_auto_apply.run_issues import clear_run_issues
from jobs_auto_apply.technical_failures import record_technical_failure, stuck_job_keys, technical_failures_path
from jobs_auto_apply.utils import load_applied_jobs


class StuckJobTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.applied = self.base / "data" / "applied_jobs.json"

    def _fail(self, key: str, times: int) -> None:
        for _ in range(times):
            clear_run_issues(["wellfound"])  # each failure is its own cycle
            record_technical_failure(self.base, job_key=key, source="wellfound", title="t", reason="r")

    def test_one_failed_cycle_is_retried(self):
        self._fail("wellfound:1", 1)
        self.assertEqual(stuck_job_keys(self.base), set())

    def test_second_failed_cycle_blocks_the_job(self):
        self._fail("wellfound:1", 2)
        self.assertEqual(stuck_job_keys(self.base), {"wellfound:1"})
        self.assertIn("wellfound:1", load_applied_jobs(self.applied))

    def test_blocked_job_is_tried_again_after_cooldown(self):
        self._fail("wellfound:1", 2)
        path = technical_failures_path(self.base)
        data = json.loads(path.read_text())
        old = datetime.now(timezone.utc) - timedelta(days=4)
        data["failures"]["wellfound:1"]["last_seen"] = old.isoformat()
        path.write_text(json.dumps(data))
        self.assertEqual(stuck_job_keys(self.base), set())

    def test_retry_list_ignores_stuck_jobs(self):
        # pending_retry asks for confirmed keys only: a stuck job is not "applied".
        self._fail("wellfound:1", 2)
        self.assertNotIn("wellfound:1", load_applied_jobs(self.applied, include_deferred=False))


if __name__ == "__main__":
    unittest.main()
