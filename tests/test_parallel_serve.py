import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import cli, run_issues, server
from jobs_auto_apply.utils import clear_deferred_applies, record_deferred_apply


def _state(platform, slots):
    state = server.SchedulerState(
        config_path=Path("config.yaml"),
        platform=platform,
        interval_minutes=10,
        verbose=False,
        run_on_start=True,
    )
    state.apply_lock = asyncio.Lock()
    state.slots = slots
    return state


class ParallelCyclesTest(unittest.TestCase):
    def test_cycles_run_in_parallel_up_to_the_slot_limit(self):
        running, peak, seen = 0, 0, []

        async def fake_run(config_path, platform, verbose):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            seen.append(platform)
            await asyncio.sleep(0.05)
            running -= 1
            return 1

        async def go():
            slots = asyncio.Semaphore(2)
            states = [_state(name, slots) for name in ("naukri", "hirist", "instahyre", "cutshort")]
            await asyncio.gather(*(server._run_one_cycle(s) for s in states))

        with patch("jobs_auto_apply.cli._run", fake_run):
            asyncio.run(go())
        self.assertEqual(peak, 2)
        self.assertEqual(sorted(seen), ["cutshort", "hirist", "instahyre", "naukri"])


class UnattendedPlatformsTest(unittest.TestCase):
    def test_skips_sites_that_need_a_login_nobody_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            sessions = Path(tmp)
            (sessions / "naukri.json").write_text("{}")
            config = SimpleNamespace(auth_sessions_dir=sessions, cookies_path=lambda name: sessions / f"c.{name}")
            enabled = ["naukri", "lemon", "tokyodev"]
            with patch.object(cli, "_enabled_platforms", return_value=enabled):
                runnable, need_login = cli.unattended_platforms(config, "all")
        self.assertEqual(runnable, ["naukri", "tokyodev"])
        self.assertEqual(need_login, ["lemon"])


class ScopedRunStateTest(unittest.TestCase):
    def test_clearing_one_platform_keeps_other_platforms_attempts(self):
        run_issues.clear_run_issues()
        run_issues.record_run_attempt("naukri:1")
        run_issues.record_run_attempt("hirist:2")
        run_issues.clear_run_issues(sources=["naukri"])
        self.assertEqual(run_issues.run_attempted_job_keys(), {"hirist:2"})
        run_issues.clear_run_issues()

    def test_clearing_one_platform_keeps_other_platforms_deferred_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "applied.json"
            record_deferred_apply(path, "naukri:1", {})
            record_deferred_apply(path, "hirist:2", {})
            clear_deferred_applies(path, sources=["naukri"])
            self.assertEqual(json.loads(path.read_text())["applied"], ["hirist:2"])


class SingleInstanceTest(unittest.TestCase):
    def test_second_server_cannot_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "serve.lock"
            first = server.acquire_single_instance_lock(lock)
            self.assertIsNotNone(first)
            self.assertIsNone(server.acquire_single_instance_lock(lock))
            first.close()
            self.assertIsNotNone(server.acquire_single_instance_lock(lock))


if __name__ == "__main__":
    unittest.main()
