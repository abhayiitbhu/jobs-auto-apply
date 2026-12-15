"""Read a company's open jobs from the public Greenhouse, Lever and Ashby job-board APIs."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from typing import Any

from ..utils import JobListing
from .http import get_json

SOURCE = "ats"

_TAG_RE = re.compile(r"<[^>]+>")
_REMOTE_RE = re.compile(r"\bremote\b|\banywhere\b|\bworldwide\b|\bdistributed\b", re.I)
# Part-time, contract and temporary roles are wanted; student roles are not.
_NOT_FULLTIME_RE = re.compile(r"intern|apprentice|co-?op", re.I)
# A real pay figure: a K/L/M/Cr amount or a number of 1,000 or more. Boards also list placeholders like "₹1".
_REAL_PAY_RE = re.compile(r"\d[\d,.]*\s*(k|l|lpa|lakhs?|m|cr|crores?)\b|\d{1,3}(,\d{3})+|\d{4,}", re.I)


def real_pay(summary: str) -> str:
    """The pay summary when it states an amount; empty for a placeholder."""
    return summary if _REAL_PAY_RE.search(summary or "") else ""


def html_to_text(markup: str) -> str:
    """Plain text from posting HTML (Greenhouse sends it HTML-escaped)."""
    text = html.unescape(markup or "")
    text = re.sub(r"<\s*(br|p|/p|li|/li|/h\d|/div)\b[^>]*>", "\n", text, flags=re.I)
    text = html.unescape(_TAG_RE.sub(" ", text))
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{2,}", "\n\n", text).strip()


def _when(value: Any) -> str:
    """ISO-8601 UTC from an ISO string or epoch milliseconds; empty when unknown."""
    if isinstance(value, int | float) and value > 0:
        return datetime.fromtimestamp(value / 1000, UTC).isoformat()
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).isoformat()
        except ValueError:
            return ""
    return ""


def _listing(
    *,
    kind: str,
    slug: str,
    job_id: str,
    title: str,
    company: str,
    url: str,
    description: str,
    location: str,
    remote: bool,
    posted_at: str,
    salary: str = "",
) -> JobListing:
    meta: dict[str, Any] = {
        "ats": kind,
        "ats_slug": slug,
        "ats_job_id": job_id,
        "location": location,
        "remote": remote,
        "posted_at": posted_at,
    }
    if salary:
        meta["listed_salary"] = salary
    return JobListing(
        job_id=f"{kind}-{slug.lower()}-{job_id}",
        title=title.strip(),
        company=company.strip() or slug,
        url=url,
        source=SOURCE,
        description=description,
        meta=meta,
    )


def greenhouse_jobs(payload: dict, slug: str, company: str = "") -> list[JobListing]:
    jobs = []
    for item in (payload or {}).get("jobs") or []:
        job_id = str(item.get("id") or "")
        title = str(item.get("title") or "")
        if not job_id or not title:
            continue
        location = str((item.get("location") or {}).get("name") or "")
        jobs.append(
            _listing(
                kind="greenhouse",
                slug=slug,
                job_id=job_id,
                title=title,
                company=str(item.get("company_name") or company),
                url=f"https://job-boards.greenhouse.io/{slug}/jobs/{job_id}",
                description=html_to_text(str(item.get("content") or "")),
                location=location,
                remote=bool(_REMOTE_RE.search(location)),
                posted_at=_when(item.get("first_published") or item.get("updated_at")),
            )
        )
    return jobs


def lever_jobs(payload: list, slug: str, company: str = "") -> list[JobListing]:
    jobs = []
    for item in payload if isinstance(payload, list) else []:
        job_id = str(item.get("id") or "")
        title = str(item.get("text") or "")
        categories = item.get("categories") or {}
        if not job_id or not title or _NOT_FULLTIME_RE.search(str(categories.get("commitment") or "")):
            continue
        locations = [str(x) for x in categories.get("allLocations") or [] if x] or [
            str(categories.get("location") or "")
        ]
        location = " / ".join(x for x in locations if x)
        lists = "\n\n".join(
            f"{block.get('text', '')}\n{html_to_text(str(block.get('content') or ''))}"
            for block in item.get("lists") or []
        )
        description = "\n\n".join(
            part
            for part in (str(item.get("descriptionPlain") or ""), lists, str(item.get("additionalPlain") or ""))
            if part.strip()
        )
        jobs.append(
            _listing(
                kind="lever",
                slug=slug,
                job_id=job_id,
                title=title,
                company=company,
                url=str(item.get("applyUrl") or f"https://jobs.lever.co/{slug}/{job_id}/apply"),
                description=description,
                location=location,
                remote=str(item.get("workplaceType") or "").lower() == "remote" or bool(_REMOTE_RE.search(location)),
                posted_at=_when(item.get("createdAt")),
            )
        )
    return jobs


def ashby_jobs(payload: dict, slug: str, company: str = "") -> list[JobListing]:
    jobs = []
    for item in (payload or {}).get("jobs") or []:
        job_id = str(item.get("id") or "")
        title = str(item.get("title") or "")
        if not job_id or not title or item.get("isListed") is False:
            continue
        if _NOT_FULLTIME_RE.search(str(item.get("employmentType") or "")):
            continue
        locations = [str(item.get("location") or "")] + [
            str(x.get("location") or "") for x in item.get("secondaryLocations") or []
        ]
        location = " / ".join(x for x in locations if x)
        remote = bool(item.get("isRemote")) or str(item.get("workplaceType") or "").lower() == "remote"
        compensation = item.get("compensation") or {}
        jobs.append(
            _listing(
                kind="ashby",
                slug=slug,
                job_id=job_id,
                title=title,
                company=company,
                url=str(item.get("applyUrl") or f"https://jobs.ashbyhq.com/{slug}/{job_id}/application"),
                description=str(item.get("descriptionPlain") or "")
                or html_to_text(str(item.get("descriptionHtml") or "")),
                location=location,
                remote=remote,
                posted_at=_when(item.get("publishedAt")),
                salary=real_pay(str(compensation.get("compensationTierSummary") or "")),
            )
        )
    return jobs


def board_url(kind: str, slug: str) -> str:
    return {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
    }[kind]


def fetch_board(kind: str, slug: str, company: str = "") -> list[JobListing] | None:
    """The board's open jobs; None when the board does not exist. Raises ``FetchError`` when it
    could not be read this time."""
    payload = get_json(board_url(kind, slug), strict=True)
    if payload is None or (isinstance(payload, dict) and payload.get("ok") is False):
        return None
    parse = {"greenhouse": greenhouse_jobs, "lever": lever_jobs, "ashby": ashby_jobs}[kind]
    return parse(payload, slug, company)


def greenhouse_board_name(slug: str) -> str | None:
    """The company name on a Greenhouse board, or None when there is no such board."""
    payload = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
    return str(payload.get("name") or "") if isinstance(payload, dict) and "name" in payload else None


def greenhouse_questions(slug: str, job_id: str) -> dict | None:
    """The application form of one Greenhouse job: questions, plus location and compliance questions."""
    payload = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}?questions=true")
    return payload if isinstance(payload, dict) else None
