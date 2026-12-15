import unittest

from playwright.async_api import async_playwright

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.sites.generic import _EXTRACT_JS, _parse_card
from jobs_auto_apply.sites.registry import SITES

# TokyoDev lists one <li> per company: name, tagline, then each job link. Links past
# the first few are collapsed, so their innerText is empty.
TOKYODEV = """
<ul><li>
  <h3>HENNGE</h3><p>A top cloud security service.</p>
  <a href="/companies/hennge/jobs/mobile-ios-engineer">Mobile (iOS) Engineer - HENNGE Access Control</a>
  <div style="display:none">
    <a href="/companies/hennge/jobs/platform-engineer">Platform Engineer (Infrastructure)</a>
  </div>
</li></ul>
"""

# Japan Dev puts an empty full-card overlay link first; only its aria-label names the job.
JAPANDEV = """
<div>
  <a href="/jobs/exawizards/exawizards-sre-bsjnp4" class="job-item__mobile-link" aria-label="DevOps Engineer"></a>
  <a href="/jobs/exawizards/exawizards-sre-bsjnp4" class="job-item__title">DevOps Engineer</a>
</div>
"""

# A link that wraps the whole card: title first, company second.
WRAPPED = """
<a href="/companies/acme/jobs/backend"><div>Backend Engineer</div><div>Acme</div></a>
"""


class SiteListingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(headless=True)
        self.page = await self.browser.new_page()

    async def asyncTearDown(self):
        await self.browser.close()
        await self.pw.stop()

    async def _cards(self, key: str, html: str) -> list[tuple[str, str]]:
        spec = SITES[key]
        # Serve the page at the site's own origin: the extractor keeps same-origin links only.
        await self.page.route(f"{spec.origin}/**", lambda route: route.fulfill(content_type="text/html", body=html))
        await self.page.goto(f"{spec.origin}/jobs")
        rows = await self.page.evaluate(_EXTRACT_JS, spec.job_href_pattern)
        return [_parse_card(spec, row["url"], row["lines"], row.get("label", "")) for row in rows]

    async def test_tokyodev_titles_are_jobs_not_the_company(self):
        self.assertEqual(
            await self._cards("tokyodev", TOKYODEV),
            [
                ("Mobile (iOS) Engineer - HENNGE Access Control", "HENNGE"),
                ("Platform Engineer (Infrastructure)", "HENNGE"),
            ],
        )

    async def test_japandev_title_comes_from_the_overlay_label(self):
        cards = await self._cards("japandev", JAPANDEV)
        self.assertEqual([title for title, _company in cards], ["DevOps Engineer"])

    async def test_card_wide_link_keeps_title_then_company(self):
        self.assertEqual(await self._cards("tokyodev", WRAPPED), [("Backend Engineer", "Acme")])


class ParseCardTest(unittest.TestCase):
    def test_call_to_action_label_is_not_a_title(self):
        spec = SITES["tokyodev"]
        self.assertEqual(
            _parse_card(spec, "https://x/companies/a/jobs/b", ["Backend Engineer", "Acme"], "Apply now"),
            ("Backend Engineer", "Acme"),
        )


if __name__ == "__main__":
    unittest.main()
