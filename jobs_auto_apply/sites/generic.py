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

from .. import cutshort, japandev, weekday, yc
from ..apply_runner import run_apply_batch
from ..ats import platform as ats_platform
from ..config import AppConfig, SiteFiltersConfig
from ..cookies import inject_cookies as _inject
from ..jd import extract_job_description
from ..jd_match import jd_skip_reason
from ..job_selection import best_new_per_company, company_cap, load_applied_companies
from ..page_load import goto_settled
from ..salary import salary_skip_reason
from ..site_form import apply_on_site_form
from ..skip_ledger import remember, unknown_only
from ..technical_failures import clear_technical_failure
from ..utils import JobListing, company_key, job_key, save_applied_job
from .registry import SITES, SiteSpec

logger = logging.getLogger("job_apply")

# Sites with their own module: full job text arrives with the listing.
_OWN_MODULES = {"cutshort": cutshort, "workatastartup": yc, "ats": ats_platform}

_LOGIN_RE = re.compile(r"^\s*(log\s*in|sign\s*in|login)\s*$", re.I)
_APPLY_RE = re.compile(r"apply|view job|company (website|site)|visit", re.I)
_CTA_RE = re.compile(r"^(apply( now)?|view( job| details)?|details|(read|see|learn) more|more)\b", re.I)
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
    // The link's own name: visible text, else its aria-label (empty overlay links),
    // else its hidden text (collapsed rows). A card can hold a company and many jobs.
    const label = (a.innerText || a.getAttribute("aria-label") || a.textContent || "")
      .split("\\n").map((s) => s.trim()).filter(Boolean)[0] || "";
    out.push({ url: u.origin + u.pathname, lines: lines.slice(0, 6), label });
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
        if spec.key == "weekday" and urlparse(here).netloc == urlparse(spec.origin).netloc:
            # Sign-in is a popup on this same page: reloading would wipe what the user is typing.
            if await page.get_by_text(
                re.compile(r"continue with google|sign up with email|continue with phone", re.I)
            ).first.is_visible():
                return False
        else:
            await page.goto(spec.apply_url or spec.origin, wait_until="domcontentloaded")
            await page.wait_for_timeout(2500)
        if spec.key == "weekday":
            # The SPA renders its header late: wait for the feed, then look for the header's Sign in button.
            try:
                await page.get_by_text("All openings").first.wait_for(timeout=15000)
            except PlaywrightTimeout:
                return False
            return not await page.get_by_role("button", name=re.compile(r"sign\s*in", re.I)).first.is_visible()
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


def _parse_card(spec: SiteSpec, url: str, lines: list[str], label: str = "") -> tuple[str, str]:
    if spec.key == "weekday":
        # Card lines: "<n> hours ago", logo initials, title, company, description...
        rest = [
            x for x in lines if not re.search(r"\bago$|^just now$", x, re.I) and not re.fullmatch(r"[A-Z0-9]{1,3}", x)
        ]
        if len(rest) >= 2:
            return rest[0][:160], rest[1][:120]
    label = " ".join(label.split())
    if len(label) > 2 and not _CTA_RE.match(label):
        # The link names the job; the card's first other line is the company.
        title = label
        company = next((line for line in lines if line != label and not _CTA_RE.match(line)), "")
    else:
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
    # Weekday pages its results with a Next button (20 jobs a page), so max_pages counts pages there.
    paged = spec.key == "weekday"
    # Companies already at their apply limit are dropped here, so paging runs on until real candidates turn up.
    capped: set[str] = set()
    if paged and config.application.one_job_per_company:
        capped = load_applied_companies(config.applied_jobs_path, source=spec.key, cap=company_cap(config))
    for search_url in urls:
        try:
            await goto_settled(page, search_url)
            pages_to_walk = max(1, filters.max_pages) if paged else 1
            stale_pages = 0
            for page_no in range(pages_to_walk):
                if page_no:
                    next_btn = page.get_by_role("button", name=re.compile(r"^next\b", re.I)).first
                    if await next_btn.count() == 0 or not await next_btn.is_enabled():
                        break
                    await next_btn.click()
                    # Wait for the cards to actually change; a fixed pause re-read a stale page and ended the walk at 40.
                    for _ in range(20):
                        await page.wait_for_timeout(750)
                        fresh = await page.evaluate(_EXTRACT_JS, pattern)
                        if any(urldefrag(urljoin(spec.origin, r["url"]))[0] not in seen for r in fresh):
                            break
                if not paged:
                    await _scroll(page, max(1, filters.max_pages) * 3)
                rows = await page.evaluate(_EXTRACT_JS, pattern)
                before = len(seen)
                for row in rows:
                    url = urldefrag(urljoin(spec.origin, row["url"]))[0]
                    if url in seen:
                        continue
                    seen.add(url)
                    title, company = _parse_card(spec, url, row.get("lines", []), row.get("label", ""))
                    if capped and company and company != spec.label and company_key(company) in capped:
                        continue
                    meta = {}
                    if spec.key == "weekday":
                        # The card shows the job's own pay: keep it, so the gate sees it before the page opens.
                        card_pay = weekday.card_salary(row.get("lines", []))
                        if card_pay:
                            meta["listed_salary"] = card_pay
                    listings.append(
                        JobListing(job_id=_job_id(url), title=title, company=company, url=url, source=key, meta=meta)
                    )
                    if limit and len(listings) >= limit:
                        break
                if paged:
                    logger.info(
                        "%s page %d: %d new cards, %d eligible so far",
                        spec.label,
                        page_no + 1,
                        len(seen) - before,
                        len(listings),
                    )
                if limit and len(listings) >= limit:
                    break
                if paged and len(seen) == before:
                    stale_pages += 1
                    if stale_pages >= 2:
                        break  # two pages in a row with no new jobs: nothing further to walk
                else:
                    stale_pages = 0
        except Exception as exc:
            logger.warning("%s: collect failed for %s: %s", spec.label, search_url, exc)
            continue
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


def _company_already_applied(config: AppConfig, spec: SiteSpec, job: JobListing) -> bool:
    """At most ``company_max_per_platform`` roles per company on this board.

    Jobs go one at a time and each apply is saved at once, so this also holds within a batch.
    """
    if not config.application.one_job_per_company:
        return False
    if not job.company or job.company == spec.label:
        return False  # the board's own name stands in when a card names no employer
    return company_key(job.company) in load_applied_companies(
        config.applied_jobs_path, source=spec.key, cap=company_cap(config)
    )


_TOKYODEV_BLOCKERS = re.compile(r"Japan residents only|(?:Conversational|Business|Fluent|Native) Japanese", re.I)


def tokyodev_skip_reason(page_text: str) -> str:
    """Why this candidate (in India, no Japanese) cannot take the job, from the tags above the description."""
    found = _TOKYODEV_BLOCKERS.search(page_text.split("About the position")[0])
    return f"TokyoDev: {found.group(0)}" if found else ""


async def apply_to_site_job(
    page: Page, context: BrowserContext, job: JobListing, config: AppConfig, spec: SiteSpec
) -> bool | None:
    if spec.kind != "talent" and _company_already_applied(config, spec, job):
        logger.info("Skipping %s job: %s @ %s — company already at its apply limit", spec.label, job.title, job.company)
        return None
    data = None
    if spec.kind == "talent":
        # A general talent-network form: there is no job description to score.
        target = job.url
    else:
        target = job.external_url
        jd = ""
        if spec.key == "japandev" and job.meta.get("japandev_data"):
            data = job.meta["japandev_data"]  # read and judged by japandev.choose_jobs
        elif spec.key == "japandev":
            await goto_settled(page, job.url)
            data = japandev.job_data(await page.content(), job.url)
        if data:
            # The job data names the apply link, so the page's own buttons are not followed.
            reason = japandev.skip_reason(data)
            if reason:
                logger.info("Skipping %s job: %s — %s", spec.label, job.title, reason)
                remember(config, job, reason)
                return None
            jd = job.meta.get("jd") or await extract_job_description(page)
            target = job.url
        elif not (target and _is_offsite(target, spec.origin)):
            await goto_settled(page, job.url)
            if spec.key == "tokyodev":
                reason = tokyodev_skip_reason(await page.locator("body").inner_text())
                if reason:
                    logger.info("Skipping %s job: %s — %s", spec.label, job.title, reason)
                    remember(config, job, reason)
                    clear_technical_failure(config.base_dir, job_key(spec.key, job.job_id))
                    return None
            # Read now: the Apply control may navigate this tab to the form.
            jd = await extract_job_description(page)
            if spec.key == "weekday":
                # Fast Apply opens an inline form on the job page; the page's other links are Day (WhatsApp) promos.
                target = job.url
            else:
                target = target or await resolve_apply_target(page, context, spec, job)
        if _is_offsite(target, spec.origin):
            remember(config, job, "external apply link")
            logger.info("Skip external apply link (%s): %s @ %s", urlparse(target).netloc, job.title, job.company)
            return None
        reason = await asyncio.to_thread(
            jd_skip_reason, config, job.title, jd, approved=bool(job.meta.get("approved")), meta=job.meta
        )
        if reason:
            logger.info("Skipping %s job: %s — %s", spec.label, job.title, reason)
            remember(config, job, reason)
            return None
        pay_src = jd
        if spec.key == "weekday":
            # The JD scrape can miss the pay line: without one, the salary gate lets the job through.
            pay_src = f"{jd}\n{await weekday.pay_text(page)}"
        reason = salary_skip_reason(config, meta=job.meta, jd=pay_src)
        if reason:
            logger.info("Skipping %s job: %s — %s", spec.label, job.title, reason)
            remember(config, job, reason)
            return None

    if config.application.dry_run:
        logger.info("[DRY RUN] Would apply via %s for %s @ %s", target, job.title, job.company)
        return None

    if spec.key == "japandev" and data:
        return await japandev.apply(page, job, config, data, jd)

    if spec.key == "weekday":
        submitted = await weekday.apply(page, job, config)
    else:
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
    eligible = []
    for job in unknown_only(config, jobs):
        reason = salary_skip_reason(config, meta=job.meta, jd=job.description) or jd_skip_reason(
            config, job.title, job.description, approved=bool(job.meta.get("approved")), meta=job.meta
        )
        if reason:
            remember(config, job, reason)
        else:
            eligible.append(job)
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
        elif key == "ats":
            # Daily cap: rank by resume match and spend it on the best fits first.
            jobs = await asyncio.to_thread(ats_platform.choose_jobs, config, jobs)
        elif key == "japandev":
            # Title rules and resume similarity first, then Claude in batches, before any apply.
            jobs = await japandev.choose_jobs(page, config, jobs)
        elif key in _OWN_MODULES:
            # Gate before choosing, so a company's best role is one that can actually be applied to.
            jobs = await asyncio.to_thread(_eligible_best, config, jobs)

        # Shared path: daily cap, pacing, block detection, retries.
        return await run_apply_batch(jobs, config, page, context, apply_one, workers=1)

    return apply_batch
