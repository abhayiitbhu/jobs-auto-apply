import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from playwright.async_api import async_playwright

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.technical_failures import load_technical_failures, record_technical_failure
from jobs_auto_apply.utils import JobListing
from jobs_auto_apply.wellfound.apply import _skip_if_location_blocked


class LocationBlockedModalTest(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_modal_is_skipped_remembered_and_not_a_failure(self):
        base = Path(tempfile.mkdtemp())
        config = SimpleNamespace(base_dir=base, applied_jobs_path=base / "applied.json")
        job = JobListing(job_id="1", title="t", company="c", url="u", source="wellfound")
        record_technical_failure(base, job_key="wellfound:1", source="wellfound", title="t", reason="r")
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content("<p>What interests you?</p><button disabled>Send application</button>")
            self.assertFalse(await _skip_if_location_blocked(page, config, job))
            for banner in (
                "This job does not support the locations on your profile.",
                "Acme is not accepting applications from your current location due to timezone constraints",
            ):
                await page.set_content(f"<p>{banner}</p><button disabled>Send application</button>")
                self.assertTrue(await _skip_if_location_blocked(page, config, job))
            await browser.close()
        self.assertIn("location blocked", json.dumps(json.loads(config.applied_jobs_path.read_text())))
        self.assertEqual(load_technical_failures(base), [])


class ChooseRelocationTest(unittest.IsolatedAsyncioTestCase):
    PAGE = """
    <label><input type="radio" name="qualification.location.action" value="living_in"> I am currently in…</label>
    <label><input type="radio" name="qualification.location.action" value="relocate_to"> I can relocate to…</label>
    <div class="select__control" onclick="document.getElementById('o').hidden=false">-</div>
    <div id="o" hidden><div id="react-select-x-option-0"
      onclick="document.querySelector('.select__control').textContent=this.textContent">Mohali Village</div></div>
    """

    async def test_picks_relocate_and_the_offered_city(self):
        from jobs_auto_apply.wellfound.modal import choose_relocation

        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(self.PAGE)
            self.assertTrue(await choose_relocation(page))
            self.assertTrue(await page.locator('input[value="relocate_to"]').is_checked())
            self.assertEqual(await page.locator(".select__control").inner_text(), "Mohali Village")
            await page.set_content("<p>no warning</p>")
            self.assertFalse(await choose_relocation(page))
            await browser.close()
