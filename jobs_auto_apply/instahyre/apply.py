from __future__ import annotations

import asyncio
import logging
import re

from playwright.async_api import BrowserContext, Page
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..apply_runner import ApplyBatchStopped, run_apply_batch
from ..company_budget import release, try_claim
from ..config import AppConfig
from ..limits import apply_cap
from ..skip_ledger import known_skips, remember, remember_key
from ..utils import JobListing, job_key, save_applied_job
from . import ui
from .auth import INSTAHYRE_OPPORTUNITIES
from .feeds import (
    InstahyreFeedSpec,
    _dismiss_apply_modal,
    _wait_for_opportunities,
    activate_feed,
    feeds_from_config,
)
from .relevance import JobPanel, RelevanceGate, experience_from_modal_text
from .search import (
    EMPLOYER_ROW,
    _scroll_load_more,
    click_view_at,
    employer_rows,
    job_id_from_card,
    parse_company_title,
)

logger = logging.getLogger("job_apply")

# The Apply/Not-interested action bar lives in the outer .application-modal-block, not in
# the inner .application-modal / .apply-modal boxes (those hold only the job panels).
# Several empty .application-modal-block shells exist in the DOM; only the live one has
# the .bar-actions bar, so key on that (`.last` is used to pick the topmost modal).
APPLY_MODAL = ".application-modal-block:has(.bar-actions), .modal.in, .modal.show, [role='dialog']"


def _instahyre_delay_ms(config: AppConfig) -> int:
    return config.application.platform_delays.instahyre_ms


async def _delay(page: Page, config: AppConfig) -> None:
    try:
        await page.wait_for_timeout(_instahyre_delay_ms(config))
    except PlaywrightError as exc:
        if "Target page, context or browser has been closed" in str(exc):
            raise
        logger.debug("Delay interrupted: %s", exc)


_PANEL_JS = """
() => {
  const root = [...document.querySelectorAll('.application-modal-block')]
    .filter((e) => e.querySelector('.bar-actions')).pop();
  if (!root) return null;
  const title = root.querySelector('.profile-info h1');
  const company = root.querySelector('.profile-info h2.company-name') || root.querySelector('.profile-info h2');
  // Company blurbs also use "description" classes: skip those and take the longest of the rest.
  const jd = [...root.querySelectorAll('[class*="description" i], [id*="description" i]')]
    .filter((e) => !/company|employer|about/i.test(`${e.className} ${e.id}`))
    .sort((a, b) => (b.innerText || '').length - (a.innerText || '').length)[0];
  return {
    jd: (jd?.innerText || '').trim(),
    title: (title?.innerText || '').trim(),
    company: (company?.innerText || '').trim(),
    text: root.innerText || '',
  };
}
"""


async def _read_panel(page: Page) -> JobPanel:
    """Title, company and required experience of the job open in the modal.

    The modal header has the title in an ``h1`` and the company in ``h2.company-name`` - read
    them directly, because the old "first .company-name" lookup returned the company as the
    title (e.g. "Senior Software Engineer @ Senior Software Engineer") and so defeated any
    role filtering.
    """
    try:
        data = await page.evaluate(_PANEL_JS)
    except PlaywrightError:
        data = None
    if isinstance(data, dict) and data.get("title"):
        title, company = str(data["title"]), str(data.get("company", ""))
        text = str(data.get("text", ""))
        return JobPanel(title, company, experience_from_modal_text(text, title), text, str(data.get("jd", "")))
    title, company = await _read_job_panel_legacy(page)
    return JobPanel(title, company)


async def _read_job_panel(page: Page) -> tuple[str, str]:
    panel = await _read_panel(page)
    return panel.title, panel.company


async def _read_job_panel_legacy(page: Page) -> tuple[str, str]:
    modal = page.locator(APPLY_MODAL)
    scope = modal.last if await modal.count() > 0 else page.locator(EMPLOYER_ROW).first
    if await modal.count() == 0 and await employer_rows(page).count() == 0:
        scope = page.locator("body")

    name_el = scope.locator(".employer-job-name .company-name, .employer-details .company-name, .modal-title, h1, h2")
    if await name_el.count() > 0:
        full = (await name_el.first.inner_text()).strip()
        if full:
            company, title = parse_company_title(full)
            return title, company

    text = await scope.inner_text()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    skip = {"view »", "view", "applied", "apply", "save", "hide", "share", "not interested"}
    filtered = [ln for ln in lines if ln.lower() not in skip]
    if not filtered:
        return "Unknown", ""
    company, title = parse_company_title(filtered[0])
    return title, company


_ADVANCE_NEXT_JOB_JS = """
() => {
  const wrap = document.querySelector(
    ".application-modal.candidate-apply-modal .application-modal-wrap"
  );
  if (!wrap) return { ok: false, reason: "no modal" };
  const scope = angular.element(wrap).scope();
  if (scope?.swipeOpp && scope?.opp) {
    scope.$apply(() => scope.swipeOpp(scope.opp, "next"));
    return { ok: true, via: "swipeOpp" };
  }
  return { ok: false, reason: "no swipeOpp" };
}
"""


_ADVANCE_POLL_MS = 100
_ADVANCE_TIMEOUT_MS = 2500


async def _wait_for_panel_change(page: Page, before: tuple[str, str], *, timeout_ms: int) -> bool:
    """Poll until the modal shows a different job than ``before`` (the swap takes 100-700ms)."""
    waited = 0
    while waited < timeout_ms:
        await page.wait_for_timeout(_ADVANCE_POLL_MS)
        waited += _ADVANCE_POLL_MS
        if await _read_job_panel(page) != before:
            return True
    return False


async def _advance_to_next_job(page: Page, config: AppConfig) -> bool:
    """Move to next job in Instahyre's apply modal queue; False when the queue is exhausted."""
    modal = page.locator(".application-modal.candidate-apply-modal")
    if await modal.count() == 0:
        return False

    before = await _read_job_panel(page)
    try:
        result = await page.evaluate(_ADVANCE_NEXT_JOB_JS)
    except Exception:
        result = None
    if isinstance(result, dict) and result.get("ok"):
        # swipeOpp was accepted: wait for the swap rather than also pressing a key, which
        # would advance a second time and silently skip a job.
        return await _wait_for_panel_change(page, before, timeout_ms=_ADVANCE_TIMEOUT_MS)

    try:
        await page.keyboard.press("ArrowRight")
    except Exception:
        return False
    return await _wait_for_panel_change(page, before, timeout_ms=_ADVANCE_TIMEOUT_MS)


async def _dismiss_modal(page: Page) -> None:
    await _dismiss_apply_modal(page)


async def _has_apply_button(page: Page) -> bool:
    scope = page.locator(APPLY_MODAL).last if await page.locator(APPLY_MODAL).count() > 0 else page
    for pattern in (r"^apply$", r"apply now", r"quick apply", r"^apply\s*»$"):
        btn = scope.get_by_role("button", name=re.compile(pattern, re.I))
        if await btn.count() > 0:
            try:
                if await btn.first.is_visible():
                    return True
            except Exception:
                continue
    return False


_EXTERNAL_APPLY = re.compile(r"company|external|website|site|career|redirect|visit", re.I)


async def _click_apply(page: Page) -> bool:
    scope = page.locator(APPLY_MODAL).last if await page.locator(APPLY_MODAL).count() > 0 else page
    for pattern in (r"^apply$", r"apply now", r"quick apply", r"^apply\s*»$"):
        btn = scope.get_by_role("button", name=re.compile(pattern, re.I))
        if await btn.count() > 0:
            try:
                if await btn.first.is_visible():
                    label = (await btn.first.inner_text()) or ""
                    if _EXTERNAL_APPLY.search(label):
                        logger.info("Skipping external apply button: %s", label.strip()[:60])
                        return False
                    await btn.first.click(timeout=5000)
                    return True
            except PlaywrightTimeout:
                continue
    fallback = scope.locator("button.btn-success, button.btn-primary").filter(has_text=re.compile(r"apply", re.I))
    if await fallback.count() > 0:
        try:
            await fallback.first.click(timeout=5000)
            return True
        except PlaywrightTimeout:
            pass
    return False


async def _try_apply_current(page: Page, config: AppConfig, feed_key: str, panel: JobPanel) -> bool:
    """Click Apply on the open job modal (already checked relevant) when the button is visible."""
    title, company = panel.title, panel.company
    if config.application.dry_run:
        if await _has_apply_button(page):
            logger.info("[DRY RUN] Would apply on Instahyre: %s @ %s", title, company or "?")
        return False
    if not await _has_apply_button(page):
        return False
    if not await _click_apply(page):
        return False
    jid = job_id_from_card(title, company, feed_key)
    key = job_key("instahyre", jid)
    save_applied_job(
        config.applied_jobs_path,
        key,
        {"source": "instahyre", "title": title, "company": company, "url": feed_key},
    )
    logger.info("Applied on Instahyre: %s @ %s", title, company or "?")
    return True


def _job_name_key(company: str, title: str) -> str:
    """Stable key for a job, matching the 'Company - Title' text of its list row."""
    return re.sub(r"[^a-z0-9]", "", f"{company} {title}".lower())


# Feed rows have no job id, so ledger entries for them are keyed by company + title.
_ROW_PREFIX = "instahyre-row:"


class _FeedStopped(ApplyBatchStopped):
    """Daily cap / block hit mid-feed; carries applies made before stopping."""

    def __init__(self, reason: Exception, applied: int) -> None:
        super().__init__(str(reason))
        self.applied = applied


_LOADING_TEXT = "hold on, loading"
_SERVER_ERROR_RE = re.compile(r"something went wrong|try again after a few minutes", re.I)
_MODAL_LOAD_TIMEOUT_MS = 10_000


async def _wait_modal_loaded(page: Page) -> None:
    """Wait out the "Hold on, loading..." spinner; stop the run if Instahyre's API is erroring.

    When the backend fails, the modal never fills and the page shows "Something went wrong.
    Please try again after a few minutes." Without this check the chain just saw an empty modal
    (no Apply button, no way to advance) and ended silently with 0 applies, cycle after cycle.
    """
    waited = 0
    while waited <= _MODAL_LOAD_TIMEOUT_MS:
        try:
            body = await page.locator("body").inner_text(timeout=2000)
        except Exception:
            return
        if _LOADING_TEXT not in body.lower():
            return
        await page.wait_for_timeout(500)
        waited += 500
    try:
        body = await page.locator("body").inner_text(timeout=2000)
    except Exception:
        body = ""
    if _SERVER_ERROR_RE.search(body):
        raise ApplyBatchStopped("Instahyre API error ('Something went wrong'); job modal never loaded. Retry later.")
    logger.warning("Instahyre job modal still loading after %ds", _MODAL_LOAD_TIMEOUT_MS // 1000)


async def _apply_chain_from_view(
    page: Page,
    config: AppConfig,
    feed_key: str,
    *,
    cap: int | None,
    already_applied: int,
    gate: RelevanceGate,
    skipped: set[str],
) -> int:
    """Walk Instahyre's modal queue: apply to relevant jobs, step past the rest.

    Jobs the relevance gate rejects are added to ``skipped`` (by name) so the caller does not
    reopen them from the top of the list on the next pass.
    """
    applied = 0
    stuck = 0

    for _ in range(500):
        if cap is not None and already_applied + applied >= cap:
            break

        try:
            await _wait_modal_loaded(page)
        except ApplyBatchStopped as exc:
            raise _FeedStopped(exc, applied) from exc

        if not await _has_apply_button(page):
            if await _advance_to_next_job(page, config):
                stuck = 0
                continue
            stuck += 1
        else:
            panel = await _read_panel(page)
            name_key = _job_name_key(panel.company, panel.title)
            if name_key in skipped:  # rejected before: step past without judging it again
                if await _advance_to_next_job(page, config):
                    stuck = 0
                    continue
                reason = "rejected earlier"
            else:
                reason = await asyncio.to_thread(gate.skip_reason, panel)
                if reason and name_key:
                    remember_key(config, _ROW_PREFIX + name_key, reason)
            claim = None
            if not reason and not config.application.dry_run:
                claim, budget = try_claim(config, source="instahyre", company=panel.company, title=panel.title)
                reason = f"company budget: {budget}" if budget else ""
            if reason:
                skipped.add(_job_name_key(panel.company, panel.title))
                logger.info("Skipping Instahyre job: %s @ %s — %s", panel.title, panel.company or "?", reason)
                if await _advance_to_next_job(page, config):
                    stuck = 0
                    continue
                stuck += 1
            elif config.application.dry_run:
                logger.info("[DRY RUN] Would apply on Instahyre: %s @ %s", panel.title, panel.company or "?")
                if await _advance_to_next_job(page, config):
                    stuck = 0
                    continue
                stuck += 1
            else:
                from ..pacing import pace_before_apply, raise_if_blocked, record_applied

                try:
                    await pace_before_apply(config, "instahyre")
                    ok = await _try_apply_current(page, config, feed_key, panel)
                    if not ok:
                        await raise_if_blocked(page, "instahyre")
                except ApplyBatchStopped as exc:
                    raise _FeedStopped(exc, applied) from exc
                finally:
                    release(claim)
                if ok:
                    record_applied(config, "instahyre")
                    applied += 1
                    stuck = 0
                    if await _advance_to_next_job(page, config):
                        continue
                else:
                    stuck += 1

        if stuck >= 8:
            logger.info("Modal apply chain ended after %d applies on this feed segment", applied)
            break

        await _delay(page, config)

    return applied


_ROW_NAMES_JS = """
() => [...document.querySelectorAll('div.employer-row')].map((row) => {
  const name = row.querySelector('.employer-job-name .company-name');
  const view = row.querySelector('#interested-btn, button.button-interested, button.btn-interested');
  return { name: (name?.innerText || '').trim(), viewable: !!view && view.offsetParent !== null };
})
"""


async def _first_unskipped_row(page: Page, skipped: set[str]) -> int | None:
    """Index of the first row that still has a View button and was not rejected earlier."""
    rows = await page.evaluate(_ROW_NAMES_JS)
    for index, row in enumerate(rows or []):
        if row.get("viewable") and re.sub(r"[^a-z0-9]", "", str(row.get("name", "")).lower()) not in skipped:
            return index
    return None


async def apply_feed(
    page: Page,
    spec: InstahyreFeedSpec,
    config: AppConfig,
    applied_ids: set[str],
    *,
    gate: RelevanceGate | None = None,
    skipped: set[str] | None = None,
) -> int:
    feed_key = await activate_feed(page, spec)
    if feed_key is None:
        return 0
    gate = gate or RelevanceGate(config)
    skipped = skipped if skipped is not None else set()

    applied = 0
    cap = apply_cap(config.application.max_jobs_per_run)
    max_pages = max(1, int(getattr(config.instahyre.filters, "max_pages", 10)))
    pages_seen = 1
    rounds = 0
    stagnant_rounds = 0

    while rounds < 60 and stagnant_rounds < 4:
        rounds += 1
        # Let lazily rendered rows appear before looking for a row to open.
        await _scroll_load_more(page, rounds=1)
        start = await _first_unskipped_row(page, skipped)
        if start is None:
            # This page holds nothing left to act on (applied rows vanish, rejected ones are
            # remembered) - results come 30 to a page, so move to the next page.
            if pages_seen < max_pages and await ui.next_page(page):
                pages_seen += 1
                stagnant_rounds = 0
                logger.info("Instahyre feed %s: page %d", spec.name, pages_seen)
                continue
            break

        logger.info(
            "Found %d employer rows on feed %s (page %d, opening row %d)",
            await employer_rows(page).count(),
            spec.name,
            pages_seen,
            start + 1,
        )
        if not await click_view_at(page, start):
            logger.warning("Could not click View on feed: %s", spec.name)
            stagnant_rounds += 1
            continue

        await page.wait_for_timeout(_instahyre_delay_ms(config))
        try:
            segment = await _apply_chain_from_view(
                page, config, feed_key, cap=cap, already_applied=applied, gate=gate, skipped=skipped
            )
        except _FeedStopped as exc:
            exc.applied += applied
            raise
        applied += segment
        await _dismiss_modal(page)

        if cap is not None and applied >= cap:
            break
        if segment > 0:
            stagnant_rounds = 0
            logger.info("Applied %d on feed %s this round (%d total on feed)", segment, spec.name, applied)
        else:
            stagnant_rounds += 1

    logger.info("Finished feed %s: %d applied, %d page(s) walked", spec.name, applied, pages_seen)
    return applied


async def apply_from_feeds(
    page: Page,
    config: AppConfig,
    applied_ids: set[str],
    *,
    search_urls: list[str] | None = None,
    feed_dicts: list[dict] | None = None,
    default_job_functions: list[str] | None = None,
    job_function_aliases: dict[str, str] | None = None,
    default_skills: str | None = None,
    skill_chip_values: dict[str, str] | None = None,
    skill_type_queries: dict[str, str] | None = None,
) -> int:
    total = 0
    gate = RelevanceGate(config)
    skipped = {key.removeprefix(_ROW_PREFIX) for key in known_skips(config) if key.startswith(_ROW_PREFIX)}
    for spec in feeds_from_config(
        search_urls=search_urls,
        feed_dicts=feed_dicts,
        default_job_functions=default_job_functions,
        job_function_aliases=job_function_aliases,
        default_skills=default_skills,
        skill_chip_values=skill_chip_values,
        skill_type_queries=skill_type_queries,
    ):
        try:
            total += await apply_feed(page, spec, config, applied_ids, gate=gate, skipped=skipped)
        except _FeedStopped as exc:
            logger.warning("%s — stopping Instahyre run after %d apply(ies)", exc, total + exc.applied)
            return total + exc.applied
        cap = apply_cap(config.application.max_jobs_per_run)
        if cap is not None and total >= cap:
            break
    return total


async def apply_to_job(
    page: Page,
    _context: BrowserContext | None,
    job: JobListing,
    config: AppConfig,
) -> bool | None:
    feed_url = str(job.meta.get("feed_url", job.url or "")).strip()
    card_index = int(job.meta.get("card_index", 0))

    if not feed_url:
        logger.warning("No Instahyre feed URL for: %s", job.title)
        return False

    if feed_url not in page.url:
        await page.goto(f"{INSTAHYRE_OPPORTUNITIES}?matching=true", wait_until="domcontentloaded", timeout=90000)
        await _delay(page, config)
        await _wait_for_opportunities(page)

    if not await click_view_at(page, card_index):
        logger.warning("Could not click View for: %s", job.title)
        return False
    await _delay(page, config)

    reason = None
    if not job.meta.get("approved"):
        reason = await asyncio.to_thread(RelevanceGate(config).skip_reason, await _read_panel(page))
    if reason:
        remember(config, job, reason)
        logger.info("Skipping Instahyre job: %s — %s", job.title, reason)
        return None

    if config.application.dry_run:
        logger.info("[DRY RUN] Would apply on Instahyre: %s", job.title)
        return None

    if not await _click_apply(page):
        logger.warning("No apply button for Instahyre job: %s", job.title)
        return False

    save_applied_job(
        config.applied_jobs_path,
        job_key("instahyre", job.job_id),
        {"source": "instahyre", "title": job.title, "company": job.company, "url": feed_url},
    )
    logger.info("Applied on Instahyre: %s @ %s", job.title, job.company or "?")
    return True


async def apply_batch(
    page: Page,
    context: BrowserContext | None,
    jobs: list[JobListing],
    config: AppConfig,
) -> int:
    # Instahyre applies sequentially (one job at a time); parallel tabs caused
    # feed/modal races, so it intentionally ignores instahyre_apply_workers.
    return await run_apply_batch(
        jobs,
        config,
        page,
        context,
        apply_to_job,
        workers=1,
    )
