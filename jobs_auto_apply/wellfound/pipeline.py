from __future__ import annotations

import asyncio
import logging
from collections import Counter

from playwright.async_api import BrowserContext, Page

from ..browser import new_worker_tab
from ..company_budget import release, try_claim
from ..config import AppConfig
from ..jd_match import jd_skip_reason
from ..job_selection import best_new_per_company, company_cap, load_applied_company_counts
from ..limits import apply_cap, scrape_limit
from ..pacing import DailyCapReached, pace_before_apply, record_applied
from ..review import enrich_job_for_review
from ..role_filter import filter_skipped_roles, role_filter_kwargs
from ..salary import floors_from_config, is_job_salary_eligible, parse_salary_ranges
from ..skip_ledger import known_skips, remember
from ..technical_failures import clear_technical_failure, record_technical_failure
from ..utils import JobListing, company_key, filter_skipped_companies, job_key
from .apply import process_wellfound_job
from .guard import (
    WellfoundAccessRestrictedError,
    WellfoundApplicationLimitReached,
    is_access_restricted,
    pause_between_jobs,
)
from .search import iter_job_listings

logger = logging.getLogger("job_apply")


async def _within_budget(config: AppConfig, job: JobListing, run) -> bool | None:
    """``run()`` while holding a slot of the company's budget; None when it has none left."""
    claim, reason = try_claim(config, source=job.source, company=job.company, title=job.title)
    if claim is None:
        logger.info("Skipping %s @ %s — company budget: %s", job.title, job.company, reason)
        return None
    try:
        return await run()
    finally:
        release(claim)


class CompanyGate:
    """Claim one opening per company while workers run in parallel (first eligible wins)."""

    def __init__(self, config: AppConfig, applied_companies: Counter[str] | set[str]) -> None:
        self._one_per = config.application.one_job_per_company
        self._cap = company_cap(config)
        self._claimed: Counter[str] = Counter(applied_companies)
        self._lock = asyncio.Lock()

    async def try_claim(self, company: str) -> bool:
        if not self._one_per:
            return True
        key = company_key(company)
        if not key:
            return True
        async with self._lock:
            if self._claimed[key] >= self._cap:
                return False
            self._claimed[key] += 1
            return True

    def release(self, company: str) -> None:
        if not self._one_per:
            return
        key = company_key(company)
        if key and self._claimed[key] > 0:
            self._claimed[key] -= 1


class ApplyBudget:
    def __init__(self, cap: int | None) -> None:
        self._cap = cap
        self.applied = 0
        self._lock = asyncio.Lock()

    async def can_apply(self) -> bool:
        if self._cap is None:
            return True
        async with self._lock:
            return self.applied < self._cap

    async def record_success(self) -> None:
        async with self._lock:
            self.applied += 1


def _quick_skip(
    job: JobListing, config: AppConfig, applied_ids: set[str], rejected: set[str] | frozenset[str] = frozenset()
) -> bool:
    key = job_key(job.source, job.job_id)
    if key in applied_ids or (key in rejected and not job.meta.get("approved")):
        return True
    if not filter_skipped_companies([job], config.profile.skip_companies):
        return True
    if not filter_skipped_roles([job], **role_filter_kwargs(config.profile)):
        return True
    if config.application.skip_ineligible_salary:
        card_text = "\n".join(
            p
            for p in (
                job.meta.get("salary_display", ""),
                job.meta.get("card_text", ""),
                job.title,
            )
            if p
        )
        if parse_salary_ranges(card_text) and not is_job_salary_eligible(
            meta=job.meta,
            modal=card_text,
            min_inr_lpa=config.application.min_inr_salary_lpa,
            floors=floors_from_config(config),
        ):
            logger.info(
                "Skipping feed salary-ineligible: %s — %s",
                job.title,
                job.meta.get("salary_display", card_text[:60]),
            )
            return True
    return False


async def _best_per_company(context: BrowserContext, config: AppConfig, jobs: list[JobListing]) -> list[JobListing]:
    """One role per company, reading full job pages only where a company has several."""
    counts = Counter(company_key(job.company) for job in jobs)
    sem = asyncio.Semaphore(max(1, config.application.enrich_workers))

    async def usable(job: JobListing) -> bool:
        key = company_key(job.company)
        if not key or counts[key] < 2:
            return True
        async with sem:
            tab = await context.new_page()
            try:
                await enrich_job_for_review(tab, config, job, with_cover_letter=False)
            except Exception as exc:
                logger.warning("Could not read %s @ %s: %s", job.title, job.company, exc)
                return False
            finally:
                await tab.close()
        if job.meta.get("eligible_to_apply") is False:
            remember(config, job, job.meta.get("block_reason") or "ineligible")
            return False
        reason = await asyncio.to_thread(jd_skip_reason, config, job.title, job.description, meta=job.meta)
        if reason:
            remember(config, job, reason)
        return not reason

    keep = await asyncio.gather(*[usable(job) for job in jobs])
    return best_new_per_company(config, [job for job, ok in zip(jobs, keep, strict=True) if ok])


async def run_wellfound_pipeline(
    page: Page,
    context: BrowserContext,
    config: AppConfig,
    applied_ids: set[str],
    *,
    already_applied: int = 0,
) -> int:
    """
    Stream listings from the search feed while workers process jobs end-to-end.

    The main tab scrolls the whole search page and keeps the best role per company.
    Then one browser tab per worker: open job → enrich → apply → next job.
    """
    workers_n = max(1, config.application.apply_workers)
    limit = scrape_limit(config.application.max_jobs_per_run, multiplier=1)
    cap = apply_cap(config.application.jobs_per_platform)
    if cap is None:
        cap = apply_cap(config.application.max_jobs_per_run)
    if cap is not None:
        cap = max(0, cap - already_applied)
        if cap == 0:
            return 0

    queue: asyncio.Queue[JobListing | None] = asyncio.Queue(maxsize=workers_n * 3)
    company_gate = CompanyGate(config, load_applied_company_counts(config.applied_jobs_path, source="wellfound"))
    budget = ApplyBudget(cap)
    max_attempts = 1 + max(0, config.application.apply_retries)
    stats = {"queued": 0, "skipped_quick": 0, "applied": 0, "failed": 0, "skipped": 0}
    stats_lock = asyncio.Lock()
    blocked = asyncio.Event()
    capped = asyncio.Event()

    async def producer() -> None:
        found: list[JobListing] = []
        rejected = known_skips(config)
        try:
            async for job in iter_job_listings(page, limit):
                if blocked.is_set() or capped.is_set():
                    break
                if await is_access_restricted(page):
                    blocked.set()
                    logger.error(
                        "Wellfound blocked this session (Access is temporarily restricted). "
                        "Stop the run, wait 30-60 min, reduce apply_workers to 2-3, "
                        "and set delay_seconds_min/max to 2-5."
                    )
                    break
                if not await budget.can_apply():
                    break
                if _quick_skip(job, config, applied_ids, rejected):
                    async with stats_lock:
                        stats["skipped_quick"] += 1
                    continue
                found.append(job)
            if not blocked.is_set() and not capped.is_set():
                for job in await _best_per_company(context, config, found):
                    if blocked.is_set() or capped.is_set():
                        break
                    await queue.put(job)
                    async with stats_lock:
                        stats["queued"] += 1
        finally:
            for _ in range(workers_n):
                await queue.put(None)

    async def worker(worker_id: int) -> None:
        tab = await new_worker_tab(context)
        try:
            while True:
                if blocked.is_set():
                    break
                job = await queue.get()
                if job is None:
                    break
                # Keep draining when capped so the producer never blocks on a full queue.
                if capped.is_set() or not await budget.can_apply():
                    continue

                label = f"[w{worker_id}]"
                success = attempted = False

                async def attempts() -> bool | None:
                    nonlocal success, attempted
                    attempted = True
                    result: bool | None = False
                    for attempt in range(1, max_attempts + 1):
                        try:
                            await pace_before_apply(config, "wellfound")
                        except DailyCapReached as exc:
                            capped.set()
                            company_gate.release(job.company)
                            logger.warning("%s %s — stopping applies.", label, exc)
                            result = None
                            break
                        try:
                            if await is_access_restricted(tab):
                                blocked.set()
                                raise WellfoundAccessRestrictedError("session blocked")
                            result = await process_wellfound_job(
                                tab,
                                context,
                                job,
                                config,
                                company_gate=company_gate,
                                label=label,
                            )
                        except WellfoundAccessRestrictedError:
                            blocked.set()
                            logger.error("%s Wellfound access restricted — stopping workers.", label)
                            break
                        except WellfoundApplicationLimitReached:
                            blocked.set()
                            logger.warning(
                                "%s Wellfound application limit reached — stopping workers.",
                                label,
                            )
                            break
                        except Exception:
                            if attempt < max_attempts:
                                logger.warning(
                                    "%s Error on %s (attempt %d/%d), retrying…",
                                    label,
                                    job.url,
                                    attempt,
                                    max_attempts,
                                )
                                await tab.wait_for_timeout(3000)
                                continue
                            logger.exception("%s Failed %s after %d attempts", label, job.url, max_attempts)
                            result = False

                        if result is True:
                            success = True
                            record_applied(config, "wellfound")
                            await budget.record_success()
                            async with stats_lock:
                                stats["applied"] += 1
                            break
                        if result is None:
                            async with stats_lock:
                                stats["skipped"] += 1
                            break
                        if attempt < max_attempts:
                            logger.warning(
                                "%s Apply failed %s @ %s (attempt %d/%d), retrying…",
                                label,
                                job.title,
                                job.company or "?",
                                attempt,
                                max_attempts,
                            )
                            await tab.wait_for_timeout(3000)
                    return result

                result = await _within_budget(config, job, attempts)
                if not attempted:  # no budget left for this company
                    async with stats_lock:
                        stats["skipped"] += 1
                    continue

                if blocked.is_set():
                    break

                if success:
                    clear_technical_failure(config.base_dir, job_key(job.source, job.job_id))
                elif result is False:
                    record_technical_failure(
                        config.base_dir,
                        job_key=job_key(job.source, job.job_id),
                        source=job.source,
                        title=job.title,
                        company=job.company,
                        url=job.url,
                        reason=f"apply not completed after {max_attempts} attempt(s)",
                    )
                    async with stats_lock:
                        stats["failed"] += 1

                if not blocked.is_set():
                    await pause_between_jobs(tab, config)
        finally:
            await tab.close()

    logger.info(
        "Pipeline: %d workers — scroll feed and apply in parallel (limit %d listings)",
        workers_n,
        limit,
    )
    producer_task = asyncio.create_task(producer())
    worker_tasks = [asyncio.create_task(worker(i + 1)) for i in range(workers_n)]
    await producer_task
    await asyncio.gather(*worker_tasks)

    logger.info(
        "Pipeline finished: %d applied, %d skipped, %d failed (%d queued from feed, %d filtered before queue)",
        stats["applied"],
        stats["skipped"],
        stats["failed"],
        stats["queued"],
        stats["skipped_quick"],
    )
    return stats["applied"]
