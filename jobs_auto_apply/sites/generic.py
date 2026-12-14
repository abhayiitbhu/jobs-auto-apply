"""Generic collect + apply engine for the config-driven sites in ``registry``."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse

from playwright.async_api import BrowserContext, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from .. import cutshort, yc
from ..apply_runner import run_apply_batch
from ..config import AppConfig, SiteFiltersConfig
from ..cookies import inject_cookies as _inject
from ..jd import extract_job_description
from ..jd_match import jd_skip_reason
from ..job_selection import best_new_per_company
from ..page_load import goto_settled
from ..salary import salary_skip_reason
from ..site_form import apply_on_site_form
from ..utils import JobListing, job_key, save_applied_job
from .registry import SITES, SiteSpec

logger = logging.getLogger("job_apply")

# Sites with their own module: full job text arrives with the listing.
_OWN_MODULES = {"cutshort": cutshort, "workatastartup": yc}

_LOGIN_RE = re.compile(r"^\s*(log\s*in|sign\s*in|login)\s*$", re.I)
_APPLY_RE = re.compile(r"apply|view job|company (website|site)|visit", re.I)
_EXTRACT_JS = """
(pattern) => {
  const re = new RegExp(pattern, "i");
  const out = [];
  const seen = new Set();
  for (const a of document.querySelectorAll("a[href]")) {
    let u;
    try { u = new URL(a.href, location.href); } catch (e) { continue; }
    if (u.origin !== location.origin) continue;
    if (!re.test(u.pathname + u.search)) continue;
    const key = u.origin + u.pathname;
    if (seen.has(key)) continue;
    seen.add(key);
    const root = a.closest("article, li, [class*=card], [class*=Card], [class*=job], [class*=Job]") || a;
    const lines = (root.innerText || a.innerText || "")
      .split("\\n").map((s) => s.trim()).filter(Boolean);
    out.push({ url: u.origin + u.pathname, lines: lines.slice(0, 6) });
  }
  return out;
}
"""


def site_filters(config: AppConfig, key: str) -> SiteFiltersConfig:
    filters = config.sites[key].filters
    if not isinstance(filters, SiteFiltersConfig):
        raise TypeError(f"{key}: expected SiteFiltersConfig, got {type(filters).__name__}")
    return filters


# --------------------------------------------------------------------------- auth


def make_inject_cookies(spec: SiteSpec):
    async def inject_cookies(context: BrowserContext, cookies_path: Path) -> None:
        await _inject(context, cookies_path, default_domain=spec.domain, required_names=None)

    return inject_cookies


def make_verify_logged_in(spec: SiteSpec):
    """Heuristic login check: no visible Log in / Sign in control.

    Public boards (``login_required=False``) always pass so collection works anonymously.
    """

    async def verify(page: Page, expected_name: str) -> bool:
        if not spec.login_required:
            return True
        # Mid sign-in (another host or a login page): navigating would wipe what the user is typing.
        here = page.url
        if here.startswith("http") and (
            _is_offsite(here, spec.origin) or any(w in urlparse(here).path.lower() for w in ("/login", "/signin"))
        ):
            return False
        await page.goto(spec.apply_url or spec.origin, wait_until="domcontentloaded")
        await page.wait_for_timeout(2500)
        path = urlparse(page.url).path.lower()
        if (
            any(w in path for w in ("/login", "/signin", "/sign-in"))
            or "account.ycombinator.com" in page.url
            or "redirect_url=" in page.url
        ):
            return False
        for role in ("link", "button"):
            ctl = page.get_by_role(role, name=_LOGIN_RE)
            if await ctl.count() > 0 and await ctl.first.is_visible():
                return False
        return True

    return verify


# ------------------------------------------------------------------------ collect


def _job_id(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def _parse_card(spec: SiteSpec, url: str, lines: list[str]) -> tuple[str, str]:
    title = lines[0] if lines else ""
    company = lines[1] if len(lines) > 1 else ""
    if not title:
        slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
        title = re.sub(r"[-_]+", " ", slug).strip().title()
    return title[:160], (company or spec.label)[:120]


async def _scroll(page: Page, rounds: int) -> None:
    for _ in range(rounds):
        await page.mouse.wheel(0, 2400)
        await page.wait_for_timeout(700)
        more = page.get_by_role("button", name=re.compile(r"load more|show more|see more", re.I))
        if await more.count() > 0:
            try:
                await more.first.click(timeout=2000)
                await page.wait_for_timeout(800)
            except PlaywrightTimeout:
                pass


async def collect_job_listings(page: Page, config: AppConfig, key: str, limit: int) -> list[JobListing]:
    spec = SITES[key]
    filters = site_filters(config, key)

    if key in _OWN_MODULES:
        urls = filters.search_urls or list(spec.search_urls)
        jobs = await _OWN_MODULES[key].collect_job_listings(page, urls, filters.max_pages, config)
        return jobs[:limit] if limit else jobs

    if spec.kind == "talent":
        url = filters.apply_url or spec.apply_url
        return [
            JobListing(
                job_id=f"{key}-talent-application",
                title=f"{spec.label} talent application",
                company=spec.label,
                url=url,
                source=key,
                external_ats=False,
            )
        ]

    urls = filters.search_urls or list(spec.search_urls)
    if not urls:
        logger.warning("%s: no search_urls configured — set sites.%s.filters.search_urls", spec.label, key)
        return []
    pattern = filters.job_href_pattern or spec.job_href_pattern
    listings: list[JobListing] = []
    seen: set[str] = set()
    for search_url in urls:
        try:
            await goto_settled(page, search_url)
            await _scroll(page, max(1, filters.max_pages) * 3)
            rows = await page.evaluate(_EXTRACT_JS, pattern)
        except Exception as exc:
            logger.warning("%s: collect failed for %s: %s", spec.label, search_url, exc)
            continue
        for row in rows:
            url = urldefrag(urljoin(spec.origin, row["url"]))[0]
            if url in seen:
                continue
            seen.add(url)
            title, company = _parse_card(spec, url, row.get("lines", []))
            listings.append(JobListing(job_id=_job_id(url), title=title, company=company, url=url, source=key))
            if limit and len(listings) >= limit:
                break
        if limit and len(listings) >= limit:
            break
    logger.info("Found %d %s job listings", len(listings), spec.label)
    return listings


# -------------------------------------------------------------------------- apply


def _is_offsite(href: str, origin: str) -> bool:
    host = urlparse(href).netloc.lower().removeprefix("www.")
    own = urlparse(origin).netloc.lower().removeprefix("www.")
    return bool(host) and not (host == own or host.endswith("." + own))


async def resolve_apply_target(page: Page, context: BrowserContext, spec: SiteSpec, job: JobListing) -> str:
    """Return the job page, or the off-site URL if the Apply control links out (caller skips those).

    Expects ``page`` to already be on ``job.url``.
    """
    control = page.get_by_role("link", name=_APPLY_RE)
    if await control.count() == 0:
        return job.url
    href = await control.first.get_attribute("href")
    if href:
        absolute = urljoin(page.url, href)
        if _is_offsite(absolute, spec.origin):
            return absolute
        return job.url
    try:
        async with context.expect_page(timeout=6000) as popup:
            await control.first.click()
        new_page = await popup.value
        await new_page.wait_for_load_state("domcontentloaded")
        target = new_page.url
        await new_page.close()
        if _is_offsite(target, spec.origin):
            return target
    except PlaywrightTimeout:
        pass
    return job.url


async def apply_to_site_job(
    page: Page, context: BrowserContext, job: JobListing, config: AppConfig, spec: SiteSpec
) -> bool | None:
    if spec.kind == "talent":
        # A general talent-network form: there is no job description to score.
        target = job.url
    else:
        target = job.external_url
        jd = ""
        if not (target and _is_offsite(target, spec.origin)):
            await goto_settled(page, job.url)
            # Read now: the Apply control may navigate this tab to the form.
            jd = await extract_job_description(page)
            target = target or await resolve_apply_target(page, context, spec, job)
        if _is_offsite(target, spec.origin):
            logger.info("Skip external apply link (%s): %s @ %s", urlparse(target).netloc, job.title, job.company)
            return None
        reason = await asyncio.to_thread(jd_skip_reason, config, job.title, jd, approved=bool(job.meta.get("approved")))
        if reason:
            logger.info("Skipping %s job: %s — %s", spec.label, job.title, reason)
            return None
        reason = salary_skip_reason(config, meta=job.meta, jd=jd)
        if reason:
            logger.info("Skipping %s job: %s — %s", spec.label, job.title, reason)
            return None

    if config.application.dry_run:
        logger.info("[DRY RUN] Would apply via %s for %s @ %s", target, job.title, job.company)
        return None

    submitted = await apply_on_site_form(page, job=job, config=config, url=target, require_form=spec.require_form)
    if not submitted:
        return submitted

    save_applied_job(
        config.applied_jobs_path,
        job_key(spec.key, job.job_id),
        {"source": spec.key, "title": job.title, "company": job.company, "url": job.url, "apply_url": target},
    )
    logger.info("Applied via %s: %s @ %s", spec.label, job.title, job.company)
    return True


def _eligible_best(config: AppConfig, jobs: list[JobListing]) -> list[JobListing]:
    eligible = [
        job
        for job in jobs
        if not salary_skip_reason(config, meta=job.meta, jd=job.description)
        and not jd_skip_reason(config, job.title, job.description, approved=bool(job.meta.get("approved")))
    ]
    return best_new_per_company(config, eligible)


def make_apply_batch(key: str):
    spec = SITES[key]

    async def apply_batch(page: Page, context: BrowserContext, jobs: list[JobListing], config: AppConfig) -> int:
        async def apply_one(pg: Page, ctx: BrowserContext | None, job: JobListing, cfg: AppConfig):
            if key in _OWN_MODULES:
                return await _OWN_MODULES[key].apply_to_job(pg, ctx, job, cfg)
            return await apply_to_site_job(pg, ctx, job, cfg, spec)

        if key == "workatastartup":
            # 5 sends a week: rank every listing and spend them on the best fits only.
            jobs = await asyncio.to_thread(yc.choose_jobs, config, jobs)
        elif key in _OWN_MODULES:
            # Gate before choosing, so a company's best role is one that can actually be applied to.
            jobs = await asyncio.to_thread(_eligible_best, config, jobs)

        # Shared path: daily cap, pacing, block detection, retries.
        return await run_apply_batch(jobs, config, page, context, apply_one, workers=1)

    return apply_batch
