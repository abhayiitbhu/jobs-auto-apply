import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobs_auto_apply.technical_failures import load_technical_failures, technical_failures_path


class PruneStaleFailuresTest(unittest.TestCase):
    def test_entries_unseen_for_two_weeks_are_dropped_from_the_file(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            path = technical_failures_path(Path(tmp))
            path.parent.mkdir(parents=True)

            def entry(days):
                return {"last_seen": (now - timedelta(days=days)).isoformat()}

            path.write_text(json.dumps({"failures": {"old": entry(15), "new": entry(13)}}))

            self.assertEqual(len(load_technical_failures(Path(tmp))), 1)
            self.assertEqual(list(json.loads(path.read_text())["failures"]), ["new"])
