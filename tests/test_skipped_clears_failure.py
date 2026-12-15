import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import apply_runner, pacing
from jobs_auto_apply.technical_failures import load_technical_failures, record_technical_failure


class SkippedJobClearsOldFailureTest(unittest.TestCase):
    def _run(self, base, apply_one):
        async def _noop(*args, **kwargs):
            return None

        job = SimpleNamespace(source="naukri", job_id="1", title="t", company="c", url="u")
        config = SimpleNamespace(
            base_dir=base,
            application=SimpleNamespace(company_max_per_window=0),
            applied_jobs_path=Path(base) / "applied_jobs.json",
        )
        with (
            patch.object(pacing, "pace_before_apply", _noop),
            patch.object(apply_runner, "record_run_attempt"),
        ):
            return asyncio.run(apply_runner._apply_job_with_retries(job, config, None, None, apply_one, max_attempts=1))

    def test_skip_without_a_new_failure_clears_the_old_entry(self):
        async def skipped(*args):
            return None

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            record_technical_failure(base, job_key="naukri:1", source="naukri", title="t", reason="old")
            self.assertIsNone(self._run(base, skipped))
            self.assertEqual(load_technical_failures(base), [])

    def test_skip_that_records_a_fresh_failure_keeps_it(self):
        async def could_not_fill(*args):
            record_technical_failure(Path(tmp), job_key="naukri:1", source="naukri", title="t", reason="fresh")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(self._run(base, could_not_fill))
            self.assertEqual(len(load_technical_failures(base)), 1)
