from __future__ import annotations

import logging
import re
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page

from .config import AppConfig, UserConfig
from .cookies import split_name
from .cover_letter import build_cover_letter, strip_markdown_emphasis
from .page_load import ensure_page_ready, goto_settled
from .resume_upload import upload_resume
from .utils import JobListing

logger = logging.getLogger("job_apply")

APPLY_BUTTON_RE = re.compile(
    r"apply(\s+for\s+this\s+job)?|submit\s+application|i'?m\s+interested",
    re.I,
)
SUBMIT_RE = re.compile(r"submit(\s+application)?|send\s+application|apply\s+now", re.I)
_TEXT_FIELD = (
    "textarea, input:not([type=radio]):not([type=checkbox]):not([type=file])"
    ":not([type=hidden]):not([type=submit]):not([type=button]):not([type=search])"
)


async def _click_first_matching(page: Page, pattern: re.Pattern[str], *, role: str = "button") -> bool:
    locator = page.get_by_role(role, name=pattern)
    if await locator.count() > 0:
        for i in range(await locator.count()):
            item = locator.nth(i)
            if await item.is_visible():
                await item.click()
                return True
    link = page.get_by_role("link", name=pattern)
    if await link.count() > 0:
        for i in range(await link.count()):
            item = link.nth(i)
            if await item.is_visible():
                await item.click()
                return True
    return False


async def _fill_by_patterns(page: Page, patterns: list[str], value: str) -> bool:
    for pattern in patterns:
        field = page.locator(
            f'input[name*="{pattern}" i], input[id*="{pattern}" i], '
            f'input[placeholder*="{pattern}" i], input[aria-label*="{pattern}" i]'
        )
        if await _fill_first_text_field(field, value):
            return True
        if await _fill_first_text_field(page.get_by_label(re.compile(pattern, re.I)), value):
            return True
    return False


async def _fill_first_text_field(matches: Locator, value: str) -> bool:
    """Name patterns also hit radios, hidden inputs and plain labelled elements: skip those."""
    fields = matches.and_(matches.page.locator(_TEXT_FIELD))
    for i in range(await fields.count()):
        item = fields.nth(i)
        if await item.is_visible() and await item.is_editable():
            await item.fill(value)
            return True
    return False


async def has_resume_or_message_field(page: Page) -> bool:
    """False for a name-and-email signup gate, which is not an application."""
    if await page.locator('input[type="file"]').count() > 0:
        return True
    return await page.locator("textarea:visible").count() > 0


async def _upload_resume(page: Page, resume_path: Path) -> bool:
    if await upload_resume(page, resume_path):
        return True
    # A plain form shows the file name only inside the native control, where text search cannot see it.
    return await page.locator('input[type="file"]').evaluate_all(
        "(els, name) => els.some(e => [...e.files].some(f => f.name === name))", resume_path.name
    )


async def _fill_full_name_and_country(page: Page, name: str, country: str) -> None:
    """For forms with one name box and a country-of-residence list."""
    field = page.get_by_label(re.compile(r"^\s*(your\s+)?(full\s+)?name\b", re.I)).or_(
        page.locator('input[name*="full_name" i], input[name*="[name]" i]')
    )
    await _fill_first_text_field(field, name)
    select = page.locator('select[name*="country" i]')
    if country and await select.count() > 0:
        try:
            await select.first.select_option(label=country, timeout=3000)
        except PlaywrightError:
            logger.debug("Country %r not offered by the form", country)


async def _choose_relocation(page: Page) -> None:
    """Tick "Yes" on a willing-to-relocate radio pair (e.g. TokyoDev's gate form rejects it blank)."""
    radios = page.locator('input[type="radio"][name*="relocat" i]')
    for i in range(await radios.count()):
        radio = radios.nth(i)
        if (await radio.get_attribute("value") or "").lower() in ("true", "yes", "1"):
            try:
                await radio.check(force=True, timeout=3000)
            except PlaywrightError:
                logger.debug("Could not tick the relocation radio")
            return


async def _fill_cover_letter(page: Page, note: str) -> None:
    note = strip_markdown_emphasis(note)
    for selector in (
        'textarea[name*="cover" i]',
        'textarea[id*="cover" i]',
        'textarea[placeholder*="cover" i]',
        'textarea[name*="message" i]',
        "textarea",
    ):
        area = page.locator(selector)
        if await area.count() > 0 and await area.first.is_visible():
            await area.first.fill(note)
            return


async def _fill_standard_fields(page: Page, user: UserConfig) -> None:
    first, last = split_name(user.name)
    await _fill_by_patterns(page, ["first_name", "firstname", "fname", "first"], first)
    await _fill_by_patterns(page, ["last_name", "lastname", "lname", "last"], last)
    await _fill_by_patterns(page, ["email", "e-mail"], user.email)
    await _fill_by_patterns(page, ["phone", "mobile", "tel"], user.phone)
    if user.linkedin:
        await _fill_by_patterns(page, ["linkedin", "linked_in", "linked in"], user.linkedin)
    if user.github:
        await _fill_by_patterns(page, ["github", "git_hub", "git hub"], user.github)


async def _open_apply_form(page: Page) -> None:
    await page.wait_for_timeout(1500)
    await _click_first_matching(page, APPLY_BUTTON_RE)


async def _submit_form(page: Page) -> bool:
    if await _click_first_matching(page, SUBMIT_RE):
        await page.wait_for_timeout(2500)
        return True
    submit = page.locator('button[type="submit"], input[type="submit"]')
    if await submit.count() > 0:
        await submit.first.click()
        await page.wait_for_timeout(2500)
        return True
    return False


async def apply_on_site_form(
    page: Page, *, job: JobListing, config: AppConfig, url: str | None = None, require_form: bool = False
) -> bool | None:
    """Fill and submit a plain application form on the site itself (no external ATS).

    None means there is no application form to fill (only with ``require_form``).
    """
    target_url = url or job.url
    logger.info("Opening application page: %s", target_url)
    await goto_settled(page, target_url)
    await ensure_page_ready(page, for_form=True)
    note = await build_cover_letter(config, job=job, page=page)

    await _open_apply_form(page)

    if config.application.dry_run:
        logger.info("[DRY RUN] Would fill form at %s", page.url)
        return False

    if require_form:
        await page.wait_for_timeout(1500)
        if not await has_resume_or_message_field(page):
            logger.info("No application form (apply by hand): %s @ %s", job.title, target_url)
            return None

    await _fill_standard_fields(page, config.user)
    await _fill_full_name_and_country(page, config.user.name, config.address.country)
    await _choose_relocation(page)
    resume_ok = await _upload_resume(page, config.resume_path)
    await _fill_cover_letter(page, note)

    for _ in range(3):
        requires_resume = await page.locator('input[type="file"]').count() > 0
        if requires_resume and not resume_ok:
            logger.warning("Resume field present but upload not confirmed on %s", page.url)
            break
        if await _submit_form(page):
            body = (await page.locator("body").inner_text()).lower()
            if any(word in body for word in ("thank you", "application received", "submitted", "success")):
                return True
            if await page.locator('input[type="file"]').count() == 0:
                return True
        await _fill_standard_fields(page, config.user)
        await _choose_relocation(page)
        resume_ok = await _upload_resume(page, config.resume_path) or resume_ok
        await _fill_cover_letter(page, note)

    logger.warning("Could not confirm submission on %s", page.url)
    return False
