import unittest

from playwright.async_api import async_playwright

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.naukri import questions as naukri_q
from jobs_auto_apply.site_form import _fill_by_patterns, has_resume_or_message_field

# Japan Dev's theme switcher: hidden radios whose name contains "mobile".
PAGE = """
<input type="radio" name="theme-mobile" style="display:none">
<div aria-label="Intelligence">not a field</div>
<input type="search" name="q">
"""


class SiteFormTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(headless=True)
        self.page = await self.browser.new_page()
        self.page.set_default_timeout(2000)

    async def asyncTearDown(self):
        await self.browser.close()
        await self.pw.stop()

    async def test_skips_controls_that_cannot_take_text(self):
        await self.page.set_content(PAGE)
        self.assertFalse(await _fill_by_patterns(self.page, ["phone", "mobile", "tel"], "99"))

    async def test_fills_the_visible_field_after_a_hidden_match(self):
        await self.page.set_content(PAGE + '<label>Mobile <input type="text" id="m"></label>')
        self.assertTrue(await _fill_by_patterns(self.page, ["phone", "mobile", "tel"], "99"))
        self.assertEqual(await self.page.input_value("#m"), "99")

    async def test_signup_gate_is_not_an_application_form(self):
        await self.page.set_content('<input placeholder="Full Name"><input type="email">')
        self.assertFalse(await has_resume_or_message_field(self.page))
        await self.page.set_content('<input type="file" style="display:none">')
        self.assertTrue(await has_resume_or_message_field(self.page))


class OthersOptionTest(unittest.TestCase):
    def test_plural_others_is_the_other_city_picker(self):
        self.assertTrue(naukri_q._is_other_city_only_options(["Others"]))


if __name__ == "__main__":
    unittest.main()
