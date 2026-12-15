"""Cutshort: listings from the JSON behind "All jobs", applies through the job page.

"Apply now" opens a message box addressed to the recruiter; "Send" is the application.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from urllib.parse import parse_qsl, urlencode, urlparse

from playwright.async_api import BrowserContext, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from .config import AppConfig
from .cover_letter import build_cover_letter, strip_markdown_emphasis
from .jd_match import jd_skip_reason
from .page_load import goto_settled
from .salary import salary_skip_reason
from .skip_ledger import remember
from .utils import JobListing, job_key, save_applied_job, should_skip_company

logger = logging.getLogger("job_apply")

ALL_JOBS = "https://cutshort.io/profile/all-jobs"
_API = "https://cutshort.io/findjobs/q"
_DEFAULT_SEARCH = f"{ALL_JOBS}?reviewingApplications=yes"
_APPLY_RE = re.compile(r"^\s*apply (now|discreetly)\s*$", re.I)
_TALKING_RE = re.compile(r"already have an active conversation", re.I)


def api_url(search_url: str, page_number: int) -> str:
    """The listing request behind an "All jobs" URL, keeping whatever filters it carries."""
    query = [(k, v) for k, v in parse_qsl(urlparse(search_url).query) if k != "page"]
    return f"{_API}?{urlencode([*query, ('page', page_number)])}"


def listing_from_result(result: dict, config: AppConfig) -> JobListing | None:
    """A job worth opening, or None when the listing data alone rules it out."""
    title = str(result.get("headline") or "").strip()
    url = str(result.get("publicUrl") or "")
    if not title or not url:
        return None
    if (result.get("matchPreferences") or {}).get("mandatoryTests"):
        return None  # needs a skill test first
    years = config.profile.years_experience
    # Allow jobs asking up to 2 years above the candidate's own years.
    if years and ((result.get("expRange") or {}).get("min") or 0) > years + 2:
        return None
    company = str(result.get("company") or "")
    # Agencies post under their own name; the client's name (or tagline) is in companyDetails.
    client = str((result.get("companyDetails") or {}).get("name") or "")
    skip = config.profile.skip_companies
    if any(name and should_skip_company(name, skip) for name in (company, client)):
        return None
    return JobListing(
        job_id=str(result["_id"]),
        title=title,
        company=company or client,
        url=url,
        source="cutshort",
        description=str(result.get("comment") or ""),
        meta={
            "listed_salary": str(result.get("salaryRangeText") or ""),
            "for_client": bool(result.get("hiringForClient")),
            "client_name": client if result.get("hiringForClient") else "",
        },
    )


async def collect_job_listings(
    page: Page, search_urls: list[str], max_pages: int, config: AppConfig
) -> list[JobListing]:
    jobs: dict[str, JobListing] = {}
    for search_url in search_urls or [_DEFAULT_SEARCH]:
        for number in range(1, max_pages + 1):
            response = await page.context.request.get(api_url(search_url, number))
            if not response.ok:
                logger.warning("Cutshort listing request failed (%s) on page %d", response.status, number)
                break
            data = await response.json()
            for result in data.get("results") or []:
                job = listing_from_result(result, config)
                if job:
                    jobs.setdefault(job.job_id, job)
            if number >= int(data.get("totalPages") or 0):
                break
    logger.info("Found %d Cutshort job listings", len(jobs))
    return list(jobs.values())


async def recruiter_message(job: JobListing, config: AppConfig) -> str:
    # For agency postings the listed company is not the employer: don't write as if it were.
    addressed = replace(job, company="your company") if job.meta.get("for_client") else job
    return strip_markdown_emphasis(await build_cover_letter(config, job=addressed, jd=job.description))


async def apply_to_job(page: Page, _context: BrowserContext | None, job: JobListing, config: AppConfig) -> bool | None:
    reason = salary_skip_reason(config, meta=job.meta, jd=job.description) or await asyncio.to_thread(
        jd_skip_reason, config, job.title, job.description, approved=bool(job.meta.get("approved")), meta=job.meta
    )
    if reason:
        logger.info("Skipping Cutshort job: %s — %s", job.title, reason)
        remember(config, job, reason)
        return None

    # The public job page only redirects here, and its other "Apply now" buttons are other jobs.
    await goto_settled(page, f"{ALL_JOBS}?jobid={job.job_id}")
    button = page.get_by_role("button", name=_APPLY_RE).first
    try:
        await button.wait_for(state="visible", timeout=10000)
    except PlaywrightTimeout:
        # Could be a slow load, not a closed job: don't hide it for the ledger's TTL.
        logger.info("No apply button (applied or closed): %s @ %s", job.title, job.company)
        return None

    if config.application.dry_run:
        logger.info("[DRY RUN] Would apply on Cutshort: %s @ %s", job.title, job.company)
        return None

    await button.click()
    message = page.locator("textarea[name=message]")
    talking = page.get_by_text(_TALKING_RE)
    skip_extra = page.get_by_role("button", name=re.compile(r"^\s*skip", re.I))
    # A "complete your talent card" popup may come first; only its optional steps can be skipped.
    for _ in range(3):
        try:
            await message.or_(talking).or_(skip_extra).first.wait_for(state="visible", timeout=15000)
        except PlaywrightTimeout:
            break
        if await message.is_visible() or await talking.count():
            break
        await skip_extra.first.click()

    sent_before = await talking.count() > 0
    if not sent_before:
        if not await message.is_visible():
            logger.warning(
                "Cutshort did not open the message box for %s — apply to one job by hand to see what it asks",
                job.url,
            )
            return False
        await message.fill(await recruiter_message(job, config))
        await page.get_by_role("button", name=re.compile(r"^\s*send\s*$", re.I)).click()
        try:
            await page.get_by_text("Message sent successfully").wait_for(timeout=15000)
        except PlaywrightTimeout:
            logger.warning("Cutshort did not confirm the message for %s", job.url)
            return False

    save_applied_job(
        config.applied_jobs_path,
        job_key("cutshort", job.job_id),
        {"source": "cutshort", "title": job.title, "company": job.company, "url": job.url},
    )
    if sent_before:
        return None
    logger.info("Applied on Cutshort: %s @ %s", job.title, job.company)
    return True
