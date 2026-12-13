import asyncio
import unittest
from pathlib import Path
from unittest.mock import patch

from jobs_auto_apply import server


def _waits_for(results):
    """Run one cycle per result; return the wait the scheduler picks after each."""
    state = server.SchedulerState(
        config_path=Path("config.yaml"),
        platform="cookie",
        interval_minutes=10,
        verbose=False,
        run_on_start=True,
    )
    queue = list(results)

    async def fake_run(config_path, platform, verbose):
        result = queue.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def go():
        state.apply_lock = asyncio.Lock()
        waits = []
        for _ in results:
            await server._run_one_cycle(state)
            waits.append(server.next_interval_minutes(state))
        return waits

    with patch("jobs_auto_apply.cli._run", fake_run):
        return asyncio.run(go())


class IdleBackoffTest(unittest.TestCase):
    def test_wait_doubles_while_cycles_apply_nothing(self):
        self.assertEqual(_waits_for([0, 0, 0]), [20, 40, 80])

    def test_wait_is_capped_at_four_hours(self):
        self.assertEqual(_waits_for([0] * 8)[-3:], [240, 240, 240])

    def test_an_apply_resets_the_wait(self):
        self.assertEqual(_waits_for([0, 0, 3]), [20, 40, 10])

    def test_failed_cycles_back_off_too(self):
        with self.assertLogs("job_apply", "ERROR"):
            waits = _waits_for([0, RuntimeError("boom"), None, 2])
        self.assertEqual(waits, [20, 40, 80, 10])


if __name__ == "__main__":
    unittest.main()
