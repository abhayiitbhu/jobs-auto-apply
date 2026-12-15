"""Japan Dev: the page has no form of its own. Its embedded job data says where to apply.

``application_url`` on Greenhouse, Lever or Ashby is filled like any ATS job. Any other link,
and the ``application_email`` relay addresses, go on the apply-by-hand list.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Page

from .ats.forms import apply_ashby, apply_greenhouse, apply_lever
from .ats.links import parse_ats_url
from .ats.manual import add_manual, load_manual
from .config import AppConfig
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


async def apply(page: Page, job: JobListing, config: AppConfig, data: dict[str, Any], jd: str) -> bool | None:
    key = job_key(job.source, job.job_id)
    url = str(data.get("application_url") or "")
    ref = parse_ats_url(url) if url else None
    if ref and ref.job_id:
        if key in load_manual(config.base_dir):
            return None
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
