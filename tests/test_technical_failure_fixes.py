from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from playwright.async_api import Error as PlaywrightError

from jobs_auto_apply import apply_runner, pacing
from jobs_auto_apply.naukri import questions as naukri_q
from jobs_auto_apply.technical_failures import load_technical_failures, record_technical_failure


class SuccessfulApplyTest(unittest.TestCase):
    def test_successful_apply_clears_old_failure(self):
        async def _noop(*args, **kwargs):
            return None

        async def _apply(*args):
            return True

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            record_technical_failure(base, job_key="hirist:abc", source="hirist", title="t", reason="r")
            job = SimpleNamespace(source="hirist", job_id="abc", title="t", company="c", url="u")
            config = SimpleNamespace(
                base_dir=base,
                application=SimpleNamespace(company_max_per_window=0),
                applied_jobs_path=base / "applied_jobs.json",
            )
            with (
                patch.object(pacing, "pace_before_apply", _noop),
                patch.object(pacing, "record_applied"),
                patch.object(apply_runner, "record_run_attempt"),
            ):
                self.assertTrue(
                    asyncio.run(apply_runner._apply_job_with_retries(job, config, None, None, _apply, max_attempts=1))
                )
            self.assertEqual(load_technical_failures(base), [])


class CityTargetsTest(unittest.TestCase):
    def test_falls_back_to_offered_cities_only_when_willing_to_relocate(self):
        options = ["Bengaluru", "Pune"]
        label = "Please select the city you are currently residing or willing to relocate to"
        for answer in ("Delhi", "No"):
            self.assertEqual(naukri_q._checkbox_targets(answer, options, label, willing=True), options)
        self.assertEqual(naukri_q._checkbox_targets("Pune", options, label, willing=True), ["Pune"])
        self.assertEqual(naukri_q._checkbox_targets("Delhi", options, label, willing=False), ["Delhi"])


class _Loc:
    """Radio click raises a non-timeout Playwright error; its wrapping label works."""

    def __init__(self, page, kind):
        self.page, self.kind = page, kind

    @property
    def first(self):
        return self

    last = first

    def locator(self, sel):
        if sel.startswith("xpath=ancestor::label"):
            return _Loc(self.page, "label")
        return _Loc(self.page, "none")

    def get_by_role(self, *args, **kwargs):
        return _Loc(self.page, "radio")

    def filter(self, **kwargs):
        return _Loc(self.page, "none")

    def nth(self, i):
        return self

    async def count(self):
        return 0 if self.kind == "none" else 1

    async def wait_for(self, **kwargs):
        return None

    async def scroll_into_view_if_needed(self):
        return None

    async def click(self, **kwargs):
        if self.kind == "radio":
            raise PlaywrightError("Element is outside of the viewport")
        self.page.clicked = True


class OffscreenRadioTest(unittest.TestCase):
    def test_offscreen_radio_falls_back_to_label(self):
        page = SimpleNamespace(clicked=False)
        page.locator = lambda sel: _Loc(page, "scope")
        self.assertTrue(asyncio.run(naukri_q._click_option_playwright(page, "Coimbatore")))
        self.assertTrue(page.clicked)
