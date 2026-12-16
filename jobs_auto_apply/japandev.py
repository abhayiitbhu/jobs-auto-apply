"""Japan Dev: the page has no form of its own. Its embedded job data says where to apply.

``application_url`` on Greenhouse, Lever or Ashby is filled like any ATS job. Any other link,
and the ``application_email`` relay addresses, go on the apply-by-hand list.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Page

from .ats.discover import title_wanted
from .ats.forms import apply_ashby, apply_greenhouse, apply_lever
from .ats.links import parse_ats_url
from .ats.manual import add_manual, load_manual
from .config import AppConfig
from .fit_check import FitCheckUnavailable, check_fit
from .skip_ledger import remember
from .utils import JobListing, job_key, save_applied_job

logger = logging.getLogger("job_apply")

APPLY = {"greenhouse": apply_greenhouse, "lever": apply_lever, "ashby": apply_ashby}

_PAYLOAD_RE = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S)
_NEEDS_JAPANESE = ("conversational", "business_level", "fluent", "native")
_FIELDS = (
    "slug",
    "application_url",
    "application_email",
    "japanese_level_enum",
    "candidate_location",
    "sponsors_visas",
    "remote_level",
    "title",
)


def job_data(html: str, url: str) -> dict[str, Any] | None:
    """The fields above for the job at ``url``; None when the page does not carry them."""
    match = _PAYLOAD_RE.search(html)
    if not match:
        return None
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    try:
        # Nuxt's flat payload: every object value is an index into one array.
        data = json.loads(match.group(1))
        for item in data:
            if isinstance(item, dict) and "application_url" in item and data[item["slug"]] == slug:
                return {k: data[item[k]] if k in item else None for k in _FIELDS}
    except (ValueError, LookupError, TypeError):
        return None
    return None


def skip_reason(data: dict[str, Any]) -> str:
    """Why this candidate (in India, no Japanese) cannot take the job; empty when they can."""
    if str(data.get("japanese_level_enum") or "").removeprefix("japanese_level_") in _NEEDS_JAPANESE:
        return "Japanese required"
    if data.get("candidate_location") == "candidate_location_japan_only":
        return "Japan residents only"
    if data.get("sponsors_visas") == "sponsors_visas_no" and data.get("remote_level") != "remote_level_full_worldwide":
        return "no visa sponsorship"
    return ""


async def choose_jobs(page: Page, config: AppConfig, jobs: list[JobListing]) -> list[JobListing]:
    """Read every job page, drop what the local gates rule out, then let Claude judge the rest in batches.

    Gates, cheapest first: Japan Dev's own fields (Japanese, residency, visa), title rules, salary and
    resume similarity (``jd_skip_reason``). Up to ``ats.fit_check_batch_size`` survivors share one Claude
    call. A kept job carries its page data, JD and verdict in ``meta``, so ``apply`` does not read or
    judge it again. A page without job data is kept as it was: ``apply_to_site_job`` handles it.
    """
    from .fit_check import batch_size, fit_check_enabled
    from .jd import extract_job_description
    from .jd_match import jd_skip_reason
    from .page_load import goto_settled
    from .salary import salary_skip_reason
    from .skip_ledger import unknown_only

    kept: list[JobListing] = []
    batch: list[JobListing] = []

    async def judge() -> None:
        if not batch:
            return
        try:
            verdicts = await asyncio.to_thread(check_fit, config, batch) if fit_check_enabled(config) else {}
        except FitCheckUnavailable as exc:
            logger.warning("Claude fit check unavailable, holding %d Japan Dev job(s): %s", len(batch), exc)
            verdicts = None
        for job in batch:
            if not fit_check_enabled(config):
                kept.append(job)
            elif verdicts is None or job.job_id not in verdicts:
                logger.warning("Claude fit check gave no verdict, holding %s", job.title)
            elif verdicts[job.job_id]:
                logger.info("Skipping Japan Dev job: %s — %s", job.title, verdicts[job.job_id])
                remember(config, job, verdicts[job.job_id])
            else:
                job.meta["fit_checked"] = True
                kept.append(job)
        batch.clear()

    for job in unknown_only(config, jobs):
        try:
            await goto_settled(page, job.url)
            data = job_data(await page.content(), job.url)
        except Exception as exc:
            logger.warning("Japan Dev page unreadable, trying again at apply: %s (%s)", job.url, exc)
            kept.append(job)
            continue
        if not data:
            kept.append(job)
            continue
        jd = await extract_job_description(page)
        # The collected title comes from the card or the URL slug ("Groupdevops"); the job data has the real one.
        title = str(data.get("title") or "").strip() or job.title
        job = replace(job, title=title[:160])
        reason = skip_reason(data) or ("" if title_wanted(config, title) else f"title filter: {title!r}")
        if not reason:
            reason = salary_skip_reason(config, meta=job.meta, jd=jd) or await asyncio.to_thread(
                jd_skip_reason, config, title, jd, approved=bool(job.meta.get("approved")), meta=job.meta
            )
        if reason:
            logger.info("Skipping Japan Dev job: %s — %s", title, reason)
            remember(config, job, reason)
            continue
        batch.append(replace(job, description=jd, meta={**job.meta, "japandev_data": data, "jd": jd}))
        if len(batch) >= batch_size(config):
            await judge()
    await judge()
    return kept


async def relevant(config: AppConfig, job: JobListing, jd: str) -> bool:
    """Same bar as ATS and HN: wanted title and a strong Claude match, else not applied or listed."""
    if job.meta.get("fit_checked"):
        return True  # judged in a batch by ``choose_jobs``
    # Not batched (page unreadable in ``choose_jobs``): the collected title may be a URL slug, filter again.
    if not title_wanted(config, job.title):
        logger.info("Skipping Japan Dev job, title filter: %s", job.title)
        return False
    try:
        verdicts = await asyncio.to_thread(check_fit, config, [replace(job, description=jd)])
    except FitCheckUnavailable as exc:
        logger.warning("Claude fit check unavailable, holding %s: %s", job.title, exc)
        return False
    if job.job_id not in verdicts:
        logger.warning("Claude fit check gave no verdict, holding %s", job.title)
        return False
    reason = verdicts[job.job_id]
    if reason:
        logger.info("Skipping Japan Dev job: %s — %s", job.title, reason)
        remember(config, job, reason)
    return not reason


async def apply(page: Page, job: JobListing, config: AppConfig, data: dict[str, Any], jd: str) -> bool | None:
    key = job_key(job.source, job.job_id)
    if key in load_manual(config.base_dir) or not await relevant(config, job, jd):
        return None
    url = str(data.get("application_url") or "")
    ref = parse_ats_url(url) if url else None
    if ref and ref.job_id:
        ats_job = replace(
            job,
            url=url,
            description=jd,
            meta={**job.meta, "ats": ref.kind, "ats_slug": ref.slug, "ats_job_id": ref.job_id},
        )
        result = await APPLY[ref.kind](page, ats_job, config)
        if result:
            save_applied_job(
                config.applied_jobs_path,
                key,
                {"source": job.source, "title": job.title, "company": job.company, "url": job.url, "apply_url": url},
            )
            logger.info("Applied via Japan Dev (%s): %s @ %s", ref.kind, job.title, job.company)
        return result

    email = str(data.get("application_email") or "")
    if url or email:
        add_manual(
            config.base_dir,
            key=key,
            url=url or job.url,
            title=job.title,
            company=job.company,
            reason="apply on the company's site" if url else "apply by email",
            source=job.source,
            note=email,
        )
    else:
        logger.info("No application link or address: %s @ %s", job.title, job.url)
    return None
