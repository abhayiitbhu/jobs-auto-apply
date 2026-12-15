from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from playwright.async_api import BrowserContext, Page

from .browser import new_worker_tab
from .config import AppConfig
from .run_issues import record_run_attempt
from .technical_failures import clear_technical_failure, clear_unless_failed_since, record_technical_failure
from .utils import JobListing, job_key

logger = logging.getLogger("job_apply")

ApplyFn = Callable[
    [Page, BrowserContext | None, JobListing, AppConfig],
    Awaitable[bool | None],
]


class ApplyBatchStopped(Exception):
    """Raised to stop applying to further jobs in a batch."""


class BrowserClosed(ApplyBatchStopped):
    """Raised when the page/context/browser was closed mid-run (e.g. user quit Chrome)."""


def is_target_closed_error(exc: BaseException) -> bool:
    """True when a Playwright error means the page/context/browser is gone."""
    name = type(exc).__name__
    if name in ("TargetClosedError", "TargetClosed"):
        return True
    msg = str(exc).lower()
    return (
        "has been closed" in msg
        or "target page, context or browser" in msg
        or "target closed" in msg
        or "browser has been closed" in msg
    )


class NetworkDown(ApplyBatchStopped):
    """Raised when connectivity does not return within the wait budget."""


_NETWORK_ERROR_MARKERS = (
    "err_internet_disconnected",
    "err_network_changed",
    "err_name_not_resolved",
    "err_connection_reset",
    "err_connection_closed",
    "err_connection_refused",
    "err_connection_timed_out",
    "err_address_unreachable",
    "err_network_access_denied",
    "err_proxy_connection_failed",
    "err_timed_out",
)
NETWORK_WAIT_SECONDS = 300
NETWORK_POLL_SECONDS = 5
MAX_NETWORK_RETRIES_PER_JOB = 3


def is_network_error(exc: BaseException) -> bool:
    """True when a Playwright error is a transient connectivity failure (not a page bug)."""
    msg = str(exc).lower()
    return any(marker in msg for marker in _NETWORK_ERROR_MARKERS)


def _network_reachable(host: str = "www.naukri.com", port: int = 443, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


async def wait_for_network(
    *,
    max_wait_s: float = NETWORK_WAIT_SECONDS,
    poll_s: float = NETWORK_POLL_SECONDS,
    prefix: str = "",
) -> bool:
    """Block (async) until the internet is reachable again; False if the budget runs out."""
    waited = 0.0
    while True:
        if await asyncio.to_thread(_network_reachable):
            if waited:
                logger.info("%sNetwork restored after %.0fs", prefix, waited)
            return True
        if waited >= max_wait_s:
            return False
        if waited == 0:
            logger.warning("%sNetwork unreachable — waiting up to %.0fs for it to return", prefix, max_wait_s)
        await asyncio.sleep(poll_s)
        waited += poll_s


async def _apply_job_with_retries(
    job: JobListing,
    config: AppConfig,
    page: Page,
    context: BrowserContext | None,
    apply_one: ApplyFn,
    *,
    max_attempts: int,
    retry_backoff_ms: int = 1500,
    label: str = "",
) -> bool | None:
    """Apply to ``job`` within its company's budget: True applied, None skipped, False failed."""
    from .company_budget import release, try_claim

    prefix = f"{label} " if label else ""
    claim, reason = try_claim(config, source=job.source, company=job.company, title=job.title)
    if claim is None:
        logger.info("%sSkipping %s @ %s — company budget: %s", prefix, job.title, job.company, reason)
        record_run_attempt(job_key(job.source, job.job_id))
        return None
    try:
        return await _apply_claimed(
            job,
            config,
            page,
            context,
            apply_one,
            max_attempts=max_attempts,
            retry_backoff_ms=retry_backoff_ms,
            prefix=prefix,
        )
    finally:
        release(claim)


async def _apply_claimed(
    job: JobListing,
    config: AppConfig,
    page: Page,
    context: BrowserContext | None,
    apply_one: ApplyFn,
    *,
    max_attempts: int,
    retry_backoff_ms: int,
    prefix: str,
) -> bool | None:
    from .pacing import pace_before_apply, raise_if_blocked, record_applied

    network_retries = 0
    attempt = 0
    started = datetime.now(timezone.utc)
    while attempt < max_attempts:
        attempt += 1
        await pace_before_apply(config, job.source)
        try:
            result = await apply_one(page, context, job, config)
            if result is False:
                await raise_if_blocked(page, job.source)
        except ApplyBatchStopped:
            raise
        except Exception as exc:
            if is_target_closed_error(exc):
                # The page/context/browser was closed (often the user reopened
                # Chrome mid-run). Retrying is pointless and would crash on the
                # dead page; stop the whole batch instead of flagging this job.
                logger.error(
                    "%sBrowser/page closed during apply for %s — stopping run. "
                    "Do not open Chrome while a run is in progress.",
                    prefix,
                    job.title,
                )
                raise BrowserClosed("browser/page closed during apply") from exc
            if is_network_error(exc):
                # Connectivity blip: don't burn an attempt or flag the job as a
                # technical failure. Wait for the network, then retry the same attempt.
                if network_retries >= MAX_NETWORK_RETRIES_PER_JOB or not await wait_for_network(prefix=prefix):
                    logger.error("%sNetwork down while applying to %s — stopping run", prefix, job.title)
                    raise NetworkDown("network unavailable during apply") from exc
                network_retries += 1
                attempt -= 1
                logger.warning(
                    "%sNetwork error for %s @ %s — retrying (%d/%d)",
                    prefix,
                    job.title,
                    job.company,
                    network_retries,
                    MAX_NETWORK_RETRIES_PER_JOB,
                )
                continue
            if attempt < max_attempts:
                logger.warning(
                    "%sApply error for %s @ %s (attempt %d/%d), retrying...",
                    prefix,
                    job.title,
                    job.company,
                    attempt,
                    max_attempts,
                )
                await asyncio.sleep(retry_backoff_ms / 1000)
                continue
            logger.exception("%sFailed applying to %s after %d attempts", prefix, job.url, max_attempts)
            record_technical_failure(
                config.base_dir,
                job_key=job_key(job.source, job.job_id),
                source=job.source,
                title=job.title,
                company=job.company,
                url=job.url,
                reason=f"exception: {type(exc).__name__}: {str(exc)[:120]}",
            )
            return False

        if result is True:
            record_applied(config, job.source)
            record_run_attempt(job_key(job.source, job.job_id))
            clear_technical_failure(config.base_dir, job_key(job.source, job.job_id))
            return True
        if result is None:
            record_run_attempt(job_key(job.source, job.job_id))
            # Skipped (needs answers, already applied...): an older failure no longer describes this job.
            clear_unless_failed_since(config.base_dir, job_key(job.source, job.job_id), started)
            return None
        if attempt < max_attempts:
            logger.warning(
                "%sApply failed for %s @ %s (attempt %d/%d), retrying...",
                prefix,
                job.title,
                job.company,
                attempt,
                max_attempts,
            )
            await asyncio.sleep(retry_backoff_ms / 1000)
        else:
            logger.warning(
                "%sSkipping %s @ %s after %d failed attempts",
                prefix,
                job.title,
                job.company,
                max_attempts,
            )
    record_run_attempt(job_key(job.source, job.job_id))
    record_technical_failure(
        config.base_dir,
        job_key=job_key(job.source, job.job_id),
        source=job.source,
        title=job.title,
        company=job.company,
        url=job.url,
        reason=f"apply not completed after {max_attempts} attempt(s)",
    )
    return False


async def run_apply_batch(
    jobs: list[JobListing],
    config: AppConfig,
    page: Page,
    context: BrowserContext | None,
    apply_one: ApplyFn,
    *,
    workers: int | None = None,
) -> int:
    """Apply to jobs. Uses parallel tabs when workers > 1. No delay between jobs."""
    if not jobs:
        return 0

    max_attempts = 1 + max(0, config.application.apply_retries)
    backoff_ms = max(0, config.application.retry_backoff_ms)
    workers = max(1, workers if workers is not None else config.application.apply_workers)

    if workers <= 1 or context is None:
        applied = 0
        for job in jobs:
            try:
                result = await _apply_job_with_retries(
                    job,
                    config,
                    page,
                    context,
                    apply_one,
                    max_attempts=max_attempts,
                    retry_backoff_ms=backoff_ms,
                )
                if result is True:
                    applied += 1
            except ApplyBatchStopped as exc:
                logger.warning("%s — stopping apply batch after %d success(es)", exc, applied)
                break
        return applied

    sem = asyncio.Semaphore(workers)
    total = len(jobs)

    async def _one(job: JobListing, index: int) -> bool | None:
        async with sem:
            try:
                tab = await new_worker_tab(context)
            except Exception as exc:
                if is_target_closed_error(exc):
                    raise BrowserClosed("context closed before opening tab") from exc
                raise
            label = f"[{index}/{total}]"
            try:
                logger.info("%s Applying: %s @ %s", label, job.title, job.company)
                return await _apply_job_with_retries(
                    job,
                    config,
                    tab,
                    context,
                    apply_one,
                    max_attempts=max_attempts,
                    retry_backoff_ms=backoff_ms,
                    label=label,
                )
            finally:
                with contextlib.suppress(Exception):
                    await tab.close()

    results = await asyncio.gather(*[_one(job, i) for i, job in enumerate(jobs, 1)], return_exceptions=True)
    applied = sum(1 for ok in results if ok is True)
    if any(isinstance(r, ApplyBatchStopped) for r in results):
        logger.error(
            "Parallel apply stopped early (browser closed or network down). Applied %d before stopping.",
            applied,
        )
    else:
        for r in results:
            if isinstance(r, BaseException):
                logger.warning("Apply worker error: %s: %s", type(r).__name__, r)
    logger.info("Parallel apply finished: %d/%d succeeded (%d workers)", applied, total, workers)
    return applied
