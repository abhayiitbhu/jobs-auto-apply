import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from playwright.async_api import async_playwright

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.utils import JobListing
from jobs_auto_apply.wellfound.apply import _skip_if_external


class ExternalApplyTest(unittest.IsolatedAsyncioTestCase):
    async def test_apply_on_website_is_skipped_and_remembered(self):
        config = SimpleNamespace(applied_jobs_path=Path(tempfile.mkdtemp()) / "applied.json")
        job = JobListing(job_id="1", title="t", company="c", url="u", source="wellfound")
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content("<button>Send application</button>")
            self.assertFalse(await _skip_if_external(page, config, job))
            await page.set_content("<button>Apply on website</button>")
            self.assertTrue(await _skip_if_external(page, config, job))
            await browser.close()
        self.assertIn("wellfound", json.dumps(json.loads(config.applied_jobs_path.read_text())))


if __name__ == "__main__":
    unittest.main()
