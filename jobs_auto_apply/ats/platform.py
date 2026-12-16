"""The ``ats`` platform: company job boards on Greenhouse, Lever and Ashby.

Collect: refresh the list of known boards (see ``discover``), read every board's open jobs
from its public API, and keep the recent ones whose title and location fit. Apply: fill the
board's own form (see ``forms``).
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

from playwright.async_api import BrowserContext, Page

from ..config import AppConfig
from ..role_filter import compile_patterns
from ..skip_ledger import remember, unknown_only
from ..utils import JobListing, job_key, save_applied_job, should_skip_company
from .boards import SOURCE, fetch_board
from .discover import discover, save_store, title_wanted
from .forms import apply_ashby, apply_greenhouse, apply_lever
from .greenhouse_search import search_jobs
from .hn_email import send_hn_emails
from .http import FetchError
from .manual import load_manual

logger = logging.getLogger("job_apply")

_DROP_AFTER_MISSES = 3  # a board that is gone this many runs in a row is forgotten
_PER_COMPANY = 5  # newest roles per company passed on to scoring


def location_ok(config: AppConfig, job: JobListing) -> bool:
    settings = config.ats
    location = str(job.meta.get("location") or "")
    if settings.remote_only and not job.meta.get("remote"):
        return False
    # An invalid regex is logged and ignored, not a crash of the whole run.
    if any(p.search(location) for p in compile_patterns(settings.skip_locations, "ats.skip_locations")):
        return False
    keep = compile_patterns(settings.keep_locations, "ats.keep_locations")
    if keep and not any(p.search(location) for p in keep):
        return False
    return not _needs_other_country(config, location)


def _needs_other_country(config: AppConfig, location: str) -> bool:
    """True when the location names a country you are not authorized to work in ("Melbourne,
    Australia", "Remote (U.S.)"). A bare "Remote" or "Worldwide" names none and stays."""
    from .answers import _countries_in

    named = _countries_in(location)
    if not named:
        return False
    authorized = config.ats.work_authorized_countries or [
        getattr(getattr(config, "address", None), "country", "") or "India"
    ]
    mine = {c for name in authorized for c in _countries_in(name)}
    return not named & mine


def recent_enough(config: AppConfig, job: JobListing, now: datetime) -> bool:
    days = config.ats.max_age_days
    posted = str(job.meta.get("posted_at") or "")
    if not days or not posted:
        return True
    return now - datetime.fromisoformat(posted) <= timedelta(days=days)


def select_jobs(config: AppConfig, jobs: list[JobListing], now: datetime | None = None) -> list[JobListing]:
    """Wanted titles and locations, newest first, at most ``max_candidates``."""
    now = now or datetime.now(UTC)
    kept = [
        job
        for job in jobs
        if title_wanted(config, job.title)
        and location_ok(config, job)
        and recent_enough(config, job, now)
        and not should_skip_company(job.company, config.profile.skip_companies)
    ]
    kept.sort(key=lambda j: str(j.meta.get("posted_at") or ""), reverse=True)
    # One role per company is applied to, so a big board need not fill the whole list.
    per_company: dict[str, int] = {}
    spread = []
    for job in kept:
        key = str(job.meta.get("ats_slug") or job.company).lower()
        per_company[key] = per_company.get(key, 0) + 1
        if per_company[key] <= _PER_COMPANY:
            spread.append(job)
    cap = config.ats.max_candidates
    return spread[:cap] if cap else spread


def _read_boards(store: dict[str, Any]) -> list[JobListing]:
    boards = list(store["boards"].items())

    def read(item: tuple[str, dict]) -> list[JobListing] | None | FetchError:
        _, board = item
        try:
            return fetch_board(board["kind"], board["slug"], board.get("name") or "")
        except FetchError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(read, boards))
    jobs: list[JobListing] = []
    for (key, board), found in zip(boards, results, strict=True):
        if isinstance(found, FetchError):
            logger.debug("ATS board %s unreadable this run (%s); keeping it", key, found)
            continue
        if found is None:
            board["misses"] = int(board.get("misses", 0)) + 1
            continue
        board["misses"] = 0
        if not board.get("name") and found and found[0].company != board["slug"]:
            board["name"] = found[0].company
        jobs.extend(found)
    for key in [k for k, b in store["boards"].items() if int(b.get("misses", 0)) >= _DROP_AFTER_MISSES]:
        logger.info("ATS board gone, forgetting it: %s", key)
        del store["boards"][key]
    return jobs


def collect_sync(config: AppConfig) -> list[JobListing]:
    store = discover(config)
    jobs = _read_boards(store)
    known = {job.job_id for job in jobs}
    jobs += [job for job in search_jobs(config, store) if job.job_id not in known]
    save_store(config.base_dir, store)
    try:
        send_hn_emails(config)
    except Exception:  # mail trouble must not stop the ATS run
        logger.exception("HN: emailing applications failed")
    handed_over = set(load_manual(config.base_dir))  # already on the apply-by-hand list
    picked = select_jobs(config, [j for j in jobs if f"ats:{j.job_id}" not in handed_over])
    logger.info(
        "ATS: %d open job(s) across %d board(s); %d fit title, location and age",
        len(jobs),
        len(store["boards"]),
        len(picked),
    )
    return picked


async def collect_job_listings(page: Page, _urls: list[str], _max_pages: int, config: AppConfig) -> list[JobListing]:
    return await asyncio.to_thread(collect_sync, config)


def daily_cap(config: AppConfig) -> int:
    app = config.application
    return int((app.daily_caps or {}).get(SOURCE, app.daily_cap_per_platform) or 0)


def choose_jobs(config: AppConfig, jobs: list[JobListing], score=None) -> list[JobListing]:
    """Best resume match first, one per company, as many as today's cap still allows (plus spares).

    The cap is spent on the strongest fits rather than on whatever was posted last. Jobs under
    ``application.min_jd_score`` or ruled out by the JD (salary, no sponsorship, country)
    or by Claude's fit check are dropped.
    """
    from ..fit_check import FitCheckUnavailable, batch_size, check_fit
    from ..jd_match import jd_skip_reason, resume_jd_score, title_bonus
    from ..job_selection import company_cap, load_applied_companies, load_applied_company_counts
    from ..pacing import applied_today
    from ..salary import salary_skip_reason
    from ..utils import company_key

    cap = daily_cap(config)
    left = max(0, cap - applied_today(config, SOURCE)) if cap > 0 else len(jobs)
    if not left:
        logger.info("ATS: daily cap of %d reached", cap)
        return []
    score = score or (lambda jd: resume_jd_score(config, jd))
    minimum = config.application.min_jd_score
    cap_per_company = company_cap(config)
    applied = load_applied_companies(config.applied_jobs_path, source=SOURCE, cap=cap_per_company)
    scored: list[tuple[float, JobListing]] = []
    for job in unknown_only(config, jobs):
        if company_key(job.company) in applied:
            continue
        try:
            value = score(job.description)
        except Exception as exc:
            logger.warning("JD match unavailable for %s @ %s: %s", job.title, job.company, exc)
            value = None
        if value is not None:
            value += title_bonus(config, job.title)  # same lift jd_skip_reason gives below
        if value is not None and value < minimum:
            remember(config, job, f"JD match {value:.2f} below {minimum:.2f}")
            continue
        # No score (no model, resume or readable JD): kept, like jd_skip_reason fails open, but ranked last.
        scored.append((float("-inf") if value is None else value, job))
    # Every role stays in the ranking: when a company's best one is ruled out below (salary,
    # no sponsorship), its next best still gets the company's turn.
    ranked = sorted(scored, key=lambda pair: pair[0], reverse=True)

    chosen: list[JobListing] = []
    taken: dict[str, int] = dict(load_applied_company_counts(config.applied_jobs_path, source=SOURCE))
    waiting = iter(ranked)
    while len(chosen) < left * 2:  # spares: a pick can still fail on its own form
        batch: list[tuple[float, JobListing]] = []
        for value, job in waiting:
            if taken.get(company_key(job.company), 0) >= cap_per_company:
                continue
            reason = salary_skip_reason(config, meta=job.meta, jd=job.description) or jd_skip_reason(
                config,
                job.title,
                job.description,
                meta=job.meta,
            )
            if reason:
                remember(config, job, reason)
                logger.info("Skipping ATS job: %s @ %s — %s", job.title, job.company, reason)
                continue
            batch.append((value, job))
            if len(batch) >= batch_size(config):
                break
        if not batch:
            break
        try:
            verdicts = check_fit(config, [job for _, job in batch])
        except FitCheckUnavailable as exc:
            logger.warning("Claude fit check unavailable, holding the remaining ATS jobs for the next run: %s", exc)
            break
        for value, job in batch:
            if job.job_id not in verdicts:  # not remembered: checked again on the next run
                logger.warning("Claude fit check gave no verdict, holding %s @ %s", job.title, job.company)
                continue
            reason = verdicts[job.job_id]
            if reason:
                remember(config, job, reason)
                logger.info("Skipping ATS job: %s @ %s — %s", job.title, job.company, reason)
                continue
            key = company_key(job.company)
            if len(chosen) >= left * 2 or taken.get(key, 0) >= cap_per_company:
                continue
            job.meta["jd_score"] = round(value, 3) if value != float("-inf") else None
            chosen.append(job)
            taken[key] = taken.get(key, 0) + 1
    logger.info(
        "ATS: %d of %d listings score %.2f+ (%d companies); %d apply(s) left today; best: %s",
        len(ranked),
        len(jobs),
        minimum,
        len({company_key(j.company) for _, j in ranked}),
        left,
        "; ".join(
            f"{j.title} @ {j.company} ({j.meta['jd_score']:.2f})"
            if j.meta["jd_score"] is not None
            else f"{j.title} @ {j.company} (unscored)"
            for j in chosen[:5]
        )
        or "none",
    )
    return chosen


_APPLY = {"greenhouse": apply_greenhouse, "lever": apply_lever, "ashby": apply_ashby}


async def apply_to_job(page: Page, _context: BrowserContext | None, job: JobListing, config: AppConfig) -> bool | None:
    kind = str(job.meta.get("ats") or "")
    if kind not in _APPLY:
        return None
    result = await _APPLY[kind](page, job, config)
    if result:
        save_applied_job(
            config.applied_jobs_path,
            job_key(SOURCE, job.job_id),
            {
                "source": SOURCE,
                "ats": kind,
                "title": job.title,
                "company": job.company,
                "url": job.url,
                "location": job.meta.get("location"),
            },
        )
        logger.info("Applied on %s: %s @ %s (%s)", kind, job.title, job.company, job.meta.get("location") or "")
    return result
