"""Weekday Fast Apply: the job page opens an inline form, mostly prefilled for a signed-in account.

Only empty fields are filled, from the config; the cover-letter and standard-form path is not used.
"""

from __future__ import annotations

import logging
import re

from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from .config import AppConfig
from .cookies import split_name
from .page_load import goto_settled
from .salary import parse_salary_ranges
from .utils import JobListing

logger = logging.getLogger("job_apply")

_DONE_RE = re.compile(
    r"application (submitted|sent|received)|you(?:'ve| have) applied|thanks for applying|^applied$", re.I | re.M
)


def notice_label(days: int) -> str:
    """The closest option Weekday offers for a notice period in days."""
    if days <= 0:
        return "Immediate Joiner"
    for limit, label in ((15, "15 Days"), (30, "30 Days"), (45, "45 Days"), (60, "2 Months"), (90, "3 Months")):
        if days <= limit:
            return label
    return "3 Months"


async def _fill_if_empty(page: Page, locator, value: str) -> None:
    if not value or await locator.count() == 0:
        return
    field = locator.first
    if not (await field.input_value()).strip():
        await field.fill(value)


async def pay_text(page: Page) -> str:
    """Visible job-page text above "Similar jobs". The pay line can sit outside the JD block the scraper reads."""
    try:
        body = await page.locator("body").inner_text()
    except Exception:
        return ""
    return pay_lines(body)


def card_salary(lines: list[str]) -> str:
    """The job's own pay from a results card ("₹55 - 110 LPA"), or "" when the card shows none."""
    for line in lines:
        if parse_salary_ranges(line):
            return line
    return ""


def pay_lines(body: str) -> str:
    """The part of page text a pay line can come from: before "Similar jobs", without "Expected" lines."""
    lines = body.split("Similar jobs")[0].splitlines()
    # "Expected 45 LPA" is the candidate's own figure from the match panel, not the job's pay.
    return "\n".join(line for line in lines if not re.search(r"\bexpected\b", line, re.I))[:6000]


def _lpa(value: float) -> str:
    return f"{value:g}" if value else ""


async def apply(page: Page, job: JobListing, config: AppConfig, notice_days: int = 0) -> bool | None:
    await goto_settled(page, job.url)
    await page.wait_for_timeout(1500)
    button = page.get_by_role("button", name=re.compile(r"^apply for this job$", re.I))
    if await button.count() == 0:
        body = await page.locator("body").inner_text()
        if _DONE_RE.search(body.split("Similar jobs")[0]):
            logger.info("Weekday: already applied: %s @ %s", job.title, job.company)
            return True
        logger.info("Weekday: no Apply button (closed or apply by hand): %s @ %s", job.title, job.company)
        return None
    await button.first.click()
    await page.wait_for_selector('button:has-text("Submit application")', timeout=15000)

    user, comp = config.user, config.compensation
    first, last = split_name(user.name)
    text = page.locator('input[type="text"]')
    await _fill_if_empty(page, text.nth(0), first)
    await _fill_if_empty(page, text.nth(1), last)
    await _fill_if_empty(page, page.locator('input[type="email"]'), user.email)
    await _fill_if_empty(page, text.nth(2), user.phone)
    await _fill_if_empty(page, page.locator('input[type="url"]'), user.linkedin or "")

    # Resume: upload only when the form shows none attached.
    if "No file selected" in await page.locator("body").inner_text():
        await page.locator('input[type="file"]').last.set_input_files(str(config.resume_path))
        await page.wait_for_timeout(2500)

    for placeholder, value in (
        ("e.g. 18", comp.current_fixed_lpa),
        ("e.g. 3", comp.current_variable_lpa),
        ("e.g. 6", comp.current_esops_lpa),
        ("e.g. 28", comp.expected_ctc_lpa),
    ):
        await _fill_if_empty(page, page.get_by_placeholder(placeholder), _lpa(value))

    picker = page.get_by_text("Select notice period", exact=True)
    if await picker.count() > 0:
        await picker.first.click()
        await page.get_by_text(notice_label(notice_days), exact=True).first.click()

    if config.application.dry_run:
        logger.info("[DRY RUN] Would submit Weekday form: %s @ %s", job.title, job.company)
        return None

    await page.get_by_role("button", name=re.compile(r"^submit application$", re.I)).click()
    # Signed out, Submit only opens a sign-up popup: nothing was sent. Count it only once the form closes.
    popup = page.get_by_text(re.compile(r"continue your application|continue with google", re.I)).first
    submit = page.locator('button:has-text("Submit application")')
    for _ in range(12):
        if await popup.is_visible():
            logger.warning(
                "Weekday is not signed in (sign-up popup on Submit): run `python main.py login --platform weekday`"
            )
            return False
        if await submit.count() == 0:
            return True
        await page.wait_for_timeout(1000)
    values = await page.evaluate(
        "[...document.querySelectorAll('input,select')].filter(e=>e.type!='hidden').map(e=>e.type+'='+(e.type=='file'?e.files.length:e.value))"
    )
    logger.warning("Weekday submit not confirmed (form still open): fields=%s", values)
    return False
