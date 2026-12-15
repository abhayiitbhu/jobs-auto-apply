"""Work at a Startup (YC): listings from the JSON the company list loads, applies from the job page.

"Apply" opens a message box to the founder; "Send" is the application.

The site allows 5 applications per rolling week. So instead of applying to listings in order,
every listing is scored against the resume and only the best few are sent, and once the week's
5 are used the site is left alone until the oldest of them is a week old.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from playwright.async_api import BrowserContext, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from .config import AppConfig
from .cover_letter import strip_markdown_emphasis
from .jd_match import jd_skip_reason, resume_jd_score, skills_in
from .job_selection import company_cap, load_applied_companies, load_applied_company_counts
from .page_load import goto_settled
from .profile_data import load_resume_facts
from .salary import salary_skip_reason
from .skip_ledger import remember, unknown_only
from .utils import JobListing, company_key, job_key, save_applied_job, should_skip_company

logger = logging.getLogger("job_apply")

_KEY = "workatastartup"
_FETCH = "/companies/fetch"
_PROPS_JS = "() => JSON.parse(document.querySelector('[data-page]').dataset.page).props"
_MIN_MESSAGE = 50
_MAX_WORDS = 130  # asked for 90-120; past this the model has drifted back to a cover letter
_FOUNDER_RE = re.compile(r"Reach out to (.+?) at ")

WEEKLY_LIMIT = 5  # the site's own cap: "You've reached your limit of 5 applications per week."
MIN_SCORE = 0.75  # floor for a pitch; scores top out near 0.89, so ranking does the real choosing
_WEEK = timedelta(days=7)


# ------------------------------------------------------------------------ weekly quota


def _quota_path(config: AppConfig) -> Path:
    return Path(config.base_dir) / "data" / "workatastartup_quota.json"


def sent_this_week(config: AppConfig, now: datetime) -> list[datetime]:
    """When each application of the last 7 days went out, oldest first."""
    path = Path(config.applied_jobs_path)
    if not path.exists():
        return []
    history = json.loads(path.read_text(encoding="utf-8")).get("history", [])
    times = [
        datetime.fromisoformat(entry["applied_at"])
        for entry in history
        if entry.get("source") == _KEY and entry.get("status", "applied") == "applied" and entry.get("applied_at")
    ]
    return sorted(t for t in times if now - t < _WEEK)


def _read_quota(config: AppConfig) -> dict:
    path = _quota_path(config)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def next_window(config: AppConfig, now: datetime | None = None) -> datetime | None:
    """When applying may resume, or None if an application can go out now."""
    now = now or datetime.now(UTC)
    sent = sent_this_week(config, now)
    opens = [sent[0] + _WEEK] if len(sent) >= WEEKLY_LIMIT else []
    blocked = _read_quota(config).get("blocked_until")
    if blocked and datetime.fromisoformat(blocked) > now:
        opens.append(datetime.fromisoformat(blocked))
    return max(opens) if opens else None


def slots_left(config: AppConfig, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    if next_window(config, now):
        return 0
    return max(0, WEEKLY_LIMIT - len(sent_this_week(config, now)))


def _write_quota(config: AppConfig, now: datetime, *, blocked_until: datetime | None = None) -> None:
    sent = sent_this_week(config, now)
    state = {
        "last_applied_at": sent[-1].isoformat() if sent else _read_quota(config).get("last_applied_at"),
        "sent_this_week": len(sent),
        "weekly_limit": WEEKLY_LIMIT,
        "blocked_until": blocked_until.isoformat() if blocked_until else None,
    }
    path = _quota_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def record_limit(config: AppConfig, now: datetime | None = None) -> datetime:
    """The site refused for the week: wait until the oldest of this week's sends is a week old."""
    now = now or datetime.now(UTC)
    sent = sent_this_week(config, now)
    until = sent[0] + _WEEK if sent else now + _WEEK
    _write_quota(config, now, blocked_until=until)
    return until


def _when(moment: datetime) -> str:
    return moment.astimezone().strftime("%a %d %b %H:%M")


# ------------------------------------------------------------------------ choosing


def choose_jobs(config: AppConfig, jobs: list[JobListing], score=None) -> list[JobListing]:
    """The best-scoring jobs, one per company not applied to yet, as many as this week allows."""
    slots = slots_left(config)
    if not slots:
        opens = next_window(config)
        logger.info("Work at a Startup: weekly limit of %d used, next send %s", WEEKLY_LIMIT, _when(opens))
        return []
    score = score or (lambda jd: resume_jd_score(config, jd))
    cap = company_cap(config)
    applied = load_applied_companies(config.applied_jobs_path, source=_KEY, cap=cap)
    ranked = []
    for job in unknown_only(config, jobs):
        if company_key(job.company) in applied:
            continue
        reason = salary_skip_reason(config, meta=job.meta, jd=job.description)
        if reason:
            remember(config, job, reason)
            continue
        try:
            value = score(job.description)
        except Exception as exc:
            logger.warning("JD match unavailable for %s @ %s: %s", job.title, job.company, exc)
            continue
        if value is None:
            continue
        if value >= MIN_SCORE:
            ranked.append((value, job))
        else:
            remember(config, job, f"JD match {value:.2f} below {MIN_SCORE:.2f}")
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    chosen: list[JobListing] = []
    companies: dict[str, int] = dict(load_applied_company_counts(config.applied_jobs_path, source=_KEY))
    for value, job in ranked:
        if companies.get(company_key(job.company), 0) >= cap:
            continue
        companies[company_key(job.company)] = companies.get(company_key(job.company), 0) + 1
        job.meta["jd_score"] = round(value, 3)
        chosen.append(job)
    logger.info(
        "Work at a Startup: %d of %d listings score %.2f+, %d send(s) left this week; picked %s",
        len(ranked),
        len(jobs),
        MIN_SCORE,
        slots,
        "; ".join(f"{j.title} @ {j.company} ({j.meta['jd_score']:.2f})" for j in chosen[:slots]) or "none",
    )
    # Spares: a pick can still be ruled out on its own page (already applied, location, questions).
    return chosen[: slots * 3]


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
            # Allow jobs asking up to 2 years above the candidate's own years.
            if years and float(item.get("min_experience") or 0) > years + 2:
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
    opens = next_window(config)
    if opens:
        logger.info("Work at a Startup: weekly limit of %d used — not collecting until %s", WEEKLY_LIMIT, _when(opens))
        return []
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
    work = f" I build with {', '.join(skills)}, the stack your posting asks for." if skills else ""
    role = f" Most recently I was {latest['title']} at {latest['company']}." if latest.get("title") else ""
    return (
        f"Hi {founder or 'there'},\n\nI'd like to own the {job.title} work at {job.company}.{role}{work} "
        f"I can start shipping in week one. Worth a 15-minute call this week?\n\n"
        f"{facts.name.split()[0] if facts.name else ''}"
    ).strip()


def _is_apply_post(response) -> bool:
    return response.request.method == "POST" and response.url.rstrip("/").endswith("/apply")


async def apply_to_job(page: Page, _context: BrowserContext | None, job: JobListing, config: AppConfig) -> bool | None:
    if not slots_left(config):
        return None  # this week's sends are used; the remaining picks were spares
    approved = bool(job.meta.get("approved")) or "jd_score" in job.meta  # ranked already
    reason = salary_skip_reason(config, meta=job.meta, jd=job.description) or await asyncio.to_thread(
        jd_skip_reason, config, job.title, job.description, approved=approved, meta=job.meta
    )
    if not reason:
        await goto_settled(page, job.url)
        reason = skip_reason(await page.evaluate(_PROPS_JS), job.job_id)
    if reason:
        remember(config, job, reason)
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
    try:
        async with page.expect_response(_is_apply_post, timeout=20000) as sent:
            await page.get_by_role("button", name=re.compile(r"^\s*Send\s*$")).click()
        reply = await (await sent.value).json()
    except (PlaywrightTimeout, ValueError):
        reply = {}
    if reply.get("limit"):
        until = record_limit(config)
        logger.warning(
            "Work at a Startup: %s Next send %s", reply.get("reason") or "weekly limit reached.", _when(until)
        )
        return None  # not this job's fault: keep it out of technical failures
    if reply.get("success") is False:
        logger.warning("Work at a Startup refused %s: %s", job.url, reply.get("reason") or reply)
        return False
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
        {
            "source": _KEY,
            "title": job.title,
            "company": job.company,
            "url": job.url,
            "jd_score": job.meta.get("jd_score"),
        },
    )
    _write_quota(config, datetime.now(UTC))
    logger.info(
        "Applied on Work at a Startup: %s @ %s (%d of %d this week)",
        job.title,
        job.company,
        len(sent_this_week(config, datetime.now(UTC))),
        WEEKLY_LIMIT,
    )
    return True
