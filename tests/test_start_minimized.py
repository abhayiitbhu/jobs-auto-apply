import asyncio
import os
import unittest
from types import SimpleNamespace

from jobs_auto_apply import browser
from jobs_auto_apply.config import BrowserConfig


def _config(**browser_kwargs):
    return SimpleNamespace(browser=BrowserConfig(**browser_kwargs))


class StartMinimizedTest(unittest.TestCase):
    def test_minimized_launch_does_not_maximize(self):
        # Chrome ignores a minimize request on a window launched with --start-maximized.
        args = browser._browser_launch_kwargs(_config(start_minimized=True))["args"]
        self.assertNotIn("--start-maximized", args)

    def test_default_launch_still_maximizes(self):
        args = browser._browser_launch_kwargs(_config())["args"]
        self.assertIn("--start-maximized", args)

    @unittest.skipUnless(os.environ.get("HEADED_TESTS"), "opens a real Chrome window")
    def test_worker_tabs_keep_window_minimized(self):
        from playwright.async_api import async_playwright

        async def run():
            async with async_playwright() as playwright:
                config = _config(start_minimized=True, slow_mo_ms=0)
                chrome, context = await browser._create_ephemeral_context(playwright, config, None)
                try:
                    first = await context.new_page()
                    await browser.set_window_state(first, "minimized")
                    await asyncio.sleep(1.5)
                    tabs = await asyncio.gather(*(browser.new_worker_tab(context) for _ in range(4)))
                    await asyncio.sleep(1.5)
                    assert len({id(tab) for tab in tabs}) == 4
                    assert await browser.window_state(first) == "minimized"
                    for tab in tabs:
                        assert await tab.opener() is None
                        await tab.set_content("<button onclick=\"document.title='ok'\">go</button>")
                        await tab.click("button", timeout=15000)
                        assert await tab.title() == "ok"
                finally:
                    await chrome.close()

        asyncio.run(run())
