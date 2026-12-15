import tempfile
import unittest
from pathlib import Path

from playwright.async_api import async_playwright

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.site_form import _fill_full_name_and_country, _upload_resume
from jobs_auto_apply.sites.generic import tokyodev_skip_reason

FORM = """
<label>Your Full Name<input type="text" name="job_application[name]"></label>
<label>Company name<input type="text" name="company"></label>
<select name="job_application[country_code]"><option value="">-</option><option value="IN">India</option></select>
<input type="file" name="job_application[resume]" accept="application/pdf">
"""


class TokyoDevSkipTest(unittest.TestCase):
    def test_residents_only_and_japanese_jobs_are_skipped(self):
        self.assertTrue(tokyodev_skip_reason("Japan residents only\nNo Japanese required"))
        self.assertTrue(tokyodev_skip_reason("Apply from abroad\nBusiness Japanese\nAbout the position"))
        self.assertEqual(tokyodev_skip_reason("Apply from abroad\nNo Japanese required\nBusiness English"), "")
        # Only the header tags decide: the description may talk about the language freely.
        self.assertEqual(tokyodev_skip_reason("No Japanese required\nAbout the position\nBusiness Japanese helps"), "")


class TokyoDevFormTest(unittest.IsolatedAsyncioTestCase):
    async def test_name_country_and_resume_are_accepted(self):
        resume = Path(tempfile.mkdtemp()) / "cv.pdf"
        resume.write_bytes(b"%PDF-1.4")
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(FORM)
            await _fill_full_name_and_country(page, "Asha Rao", "India")
            self.assertEqual(await page.locator('[name="job_application[name]"]').input_value(), "Asha Rao")
            self.assertEqual(await page.locator('[name="company"]').input_value(), "")
            self.assertEqual(await page.locator("select").input_value(), "IN")
            self.assertTrue(await _upload_resume(page, resume))
            await browser.close()
