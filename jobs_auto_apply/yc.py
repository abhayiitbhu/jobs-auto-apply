"""Work at a Startup (YC): listings from the JSON the company list loads, applies from the job page.

"Apply" opens a message box to the founder; "Send" is the application.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re

from playwright.async_api import BrowserContext, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from .config import AppConfig
from .cover_letter import strip_markdown_emphasis
from .jd_match import jd_skip_reason, skills_in
from .page_load import goto_settled
from .profile_data import load_resume_facts
from .salary import salary_skip_reason
from .utils import JobListing, job_key, save_applied_job, should_skip_company

logger = logging.getLogger("job_apply")

_KEY = "workatastartup"
_FETCH = "/companies/fetch"
_PROPS_JS = "() => JSON.parse(document.querySelector('[data-page]').dataset.page).props"
_MIN_MESSAGE = 50
_MAX_WORDS = 130  # asked for 80-100; past this the model has drifted back to a cover letter
_FOUNDER_RE = re.compile(r"Reach out to (.+?) at ")


def listings_from_companies(payload: dict, config: AppConfig) -> list[JobListing]:
    jobs = []
    years = config.profile.years_experience
    for company in payload.get("companies") or []:
        name = str(company.get("name") or "")
        if should_skip_company(name, config.profile.skip_companies):
            continue
        for item in company.get("jobs") or []:
            title = str(item.get("title") or "").strip()
            url = str(item.get("show_path") or "")
            if not title or not url or item.get("state") != "visible":
                continue
            if item.get("job_type") != "fulltime":  # the URL filters companies, not their roles
                continue
            if years and float(item.get("min_experience") or 0) > years:
                continue
            jobs.append(
                JobListing(
                    job_id=str(item["id"]),
                    title=title,
                    company=name,
                    url=url,
                    source=_KEY,
                    description=str(item.get("description") or ""),
                    meta={"listed_salary": str(item.get("pretty_salary_range") or "")},
                )
            )
    return jobs


async def collect_job_listings(
    page: Page, search_urls: list[str], max_pages: int, config: AppConfig
) -> list[JobListing]:
    jobs: dict[str, JobListing] = {}

    def is_fetch(response) -> bool:
        return _FETCH in response.url

    for search_url in search_urls:
        try:
            async with page.expect_response(is_fetch, timeout=30000) as first:
                await page.goto(search_url, wait_until="domcontentloaded")
            response = await first.value
            for number in range(1, max_pages + 1):
                for job in listings_from_companies(await response.json(), config):
                    jobs.setdefault(job.job_id, job)
                if number == max_pages:
                    break
                async with page.expect_response(is_fetch, timeout=10000) as more:
                    await page.mouse.wheel(0, 20000)
                response = await more.value
        except PlaywrightTimeout:
            logger.info("Work at a Startup: no more companies to load for %s", search_url)
    logger.info("Found %d Work at a Startup job listings", len(jobs))
    return list(jobs.values())


def skip_reason(props: dict, job_id: str) -> str | None:
    """Why the job page itself rules an application out."""
    if props.get("appliedToCompany") or job_id in {str(i) for i in props.get("appliedJobIds") or []}:
        return "already applied to this company"
    if props.get("locationEligible") is False:
        return "location not eligible"
    if props.get("customQuestions"):
        return "has custom questions — apply by hand"
    return None


def founder_note(config: AppConfig, job: JobListing, founder: str) -> str:
    # Imported here: llm_answers and the answers package import each other, so answers must load first.
    from . import answers  # noqa: F401
    from .llm_answers import generate_founder_note_llm

    note = generate_founder_note_llm(
        config, founder=founder, job_title=job.title, company=job.company, jd=job.description
    )
    note = strip_markdown_emphasis(note or "").strip()
    if len(note) >= _MIN_MESSAGE and len(note.split()) <= _MAX_WORDS and "{" not in note and "[" not in note:
        return note

    facts = load_resume_facts(config.base_dir)
    skills = skills_in(job.description, config.profile.core_skills)[:3]
    latest = facts.experience[0] if facts.experience else {}
    work = f" I work with {', '.join(skills)}." if skills else ""
    role = f" Most recently I was {latest['title']} at {latest['company']}." if latest.get("title") else ""
    return (
        f"Hi {founder or 'there'},\n\nI'm interested in the {job.title} role at {job.company}.{role}{work} "
        f"I'd like to hear what you're building next and where I could help. Open to a short chat?\n\n"
        f"{facts.name.split()[0] if facts.name else ''}"
    ).strip()


async def apply_to_job(page: Page, _context: BrowserContext | None, job: JobListing, config: AppConfig) -> bool | None:
    approved = bool(job.meta.get("approved"))
    reason = salary_skip_reason(config, meta=job.meta, jd=job.description) or await asyncio.to_thread(
        jd_skip_reason, config, job.title, job.description, approved=approved
    )
    if not reason:
        await goto_settled(page, job.url)
        reason = skip_reason(await page.evaluate(_PROPS_JS), job.job_id)
    if reason:
        logger.info("Skipping Work at a Startup job: %s @ %s — %s", job.title, job.company, reason)
        return None

    await page.locator("a, button").filter(has_text=re.compile(r"^\s*Apply\s*$")).first.click()
    box = page.locator("textarea#apply-message")
    try:
        await box.wait_for(state="visible", timeout=10000)
    except PlaywrightTimeout:
        logger.warning("Work at a Startup did not open the message box for %s", job.url)
        return False
    heading = _FOUNDER_RE.search(await page.locator("[role=dialog]").inner_text())
    message = await asyncio.to_thread(founder_note, config, job, heading.group(1) if heading else "")
    if config.application.dry_run:
        logger.info("[DRY RUN] Would send on Work at a Startup: %s @ %s\n%s", job.title, job.company, message)
        return None

    await box.fill(message)
    await page.get_by_role("button", name=re.compile(r"^\s*Send\s*$")).click()
    try:
        await box.wait_for(state="hidden", timeout=15000)
    except PlaywrightTimeout:
        logger.warning("Work at a Startup did not accept the message for %s", job.url)
        return False

    # A closed box is not proof: ask the job page whether it counts us as applied.
    await goto_settled(page, job.url)
    props = await page.evaluate(_PROPS_JS)
    if not (props.get("appliedToCompany") or job.job_id in {str(i) for i in props.get("appliedJobIds") or []}):
        logger.warning("Work at a Startup did not confirm the application for %s", job.url)
        logger.debug("props after send: %s", json.dumps(props)[:2000])
        return False
    save_applied_job(
        config.applied_jobs_path,
        job_key(_KEY, job.job_id),
        {"source": _KEY, "title": job.title, "company": job.company, "url": job.url},
    )
    logger.info("Applied on Work at a Startup: %s @ %s", job.title, job.company)
    return True
