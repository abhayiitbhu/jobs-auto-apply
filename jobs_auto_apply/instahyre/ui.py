"""Driver for Instahyre's search UI (the redesigned opportunities page).

Layout this module targets:
  * a top search box (``#skills-drop-select-job-search-selectized``) that takes skill chips,
    plus a blue "Search" button that runs the query;
  * a left ``.facets-sidebar`` with an experience slider and Location / Job Function /
    Industry / Company Size / Companies checkbox facets (top values shown as checkboxes, any
    other value reachable through the facet's own selectize input).

Deep links (``?search=true&skills=...``) are redirected to ``?matching=true`` by the site, so
every filter has to be applied by driving these controls.
"""

from __future__ import annotations

import logging
import re

from playwright.async_api import Locator, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

logger = logging.getLogger("job_apply")

SEARCH_INPUT = "#skills-drop-select-job-search-selectized"
SEARCH_CONTROL = ".selectize-control.skills-drop-select-job-search"
SEARCH_CHIPS = f"{SEARCH_CONTROL} .selectize-input .item"
SEARCH_CHIP_REMOVE = f"{SEARCH_CONTROL} .selectize-input .item .remove"
SEARCH_OPTIONS = ".selectize-dropdown.skills-drop-select-job-search .selectize-option[data-selectable]"
SELECTED_TAB = ".tab.selected"
SLIDER_MAX = 26  # slider runs 0..25, the last notch (26) means "All"

# Facet section heading -> id of that facet's own "type to add" selectize input.
FACET_INPUTS = {
    "Location": "#locations-selectized",
    "Job Function": "#job-functions-selectized",
    "Industry": "#industries-types-selectized",
    "Companies": "#companies-selectized",
}

# Site spells cities its own way; map the common alternates onto the facet labels.
_CITY_ALIASES = {
    "bengaluru": "bangalore",
    "gurugram": "gurgaon",
    "delhi ncr": "delhi",
    "new delhi": "delhi",
    "bombay": "mumbai",
}

_COUNT_SUFFIX = re.compile(r"\s*\(\d[\d,]*\)\s*$")
_FIRST_INT = re.compile(r"\d[\d,]*")


def norm(text: str) -> str:
    """Comparison key: lowercase, only letters/digits and the + # of 'C++' / 'C#'."""
    return re.sub(r"[^a-z0-9+#]", "", text.lower())


def _label_name(label_text: str) -> str:
    """'Backend Development (6600)' -> 'Backend Development'."""
    return _COUNT_SUFFIX.sub("", " ".join(label_text.split())).strip()


def _facet_labels(page: Page, heading: str) -> Locator:
    # After a search each facet sits in its own div.filter-content next to its h6; before a
    # search the values are in a ul.checkbox following the h6. Accept either.
    h6 = f'//div[contains(@class,"facets-sidebar")]//h6[normalize-space()="{heading}"]'
    label = '//label[contains(@class,"ui-checkbox")]'
    return page.locator(
        f"xpath=({h6}/parent::div[contains(@class,'filter-content')]{label})|({h6}/following-sibling::ul[1]{label})"
    )


async def _click_and_wait_results(page: Page, target: Locator, *, timeout_ms: int = 15000) -> None:
    """Click, then wait for the resulting job_search fetch (best effort)."""
    try:
        async with page.expect_response(lambda r: "candidate_opportunities/job_search" in r.url, timeout=timeout_ms):
            await target.click(timeout=5000)
    except PlaywrightTimeout:
        # The click may have worked without a refetch (e.g. already-selected option).
        logger.debug("Instahyre: no job_search response after click")
    await page.wait_for_timeout(400)


async def result_count(page: Page) -> int | None:
    """Number on the selected results tab ('Search Results 21481'), or None."""
    tab = page.locator(SELECTED_TAB)
    if await tab.count() == 0:
        return None
    text = (await tab.first.inner_text()).strip()
    match = _FIRST_INT.search(text)
    return int(match.group(0).replace(",", "")) if match else None


async def wait_for_results(page: Page, *, timeout_ms: int = 7000) -> int:
    """Result count once the list has settled; 0 only if it stays empty for ``timeout_ms``.

    The tab briefly reads 0 while a refetch is in flight, so a zero is not trusted at once.
    """
    count = 0
    for _ in range(timeout_ms // 250):
        count = await result_count(page) or 0
        if count > 0:
            return count
        await page.wait_for_timeout(250)
    return count


async def _first_row_name(page: Page) -> str:
    row = page.locator("div.employer-row .employer-job-name .company-name")
    return (await row.first.inner_text()).strip() if await row.count() > 0 else ""


async def next_page(page: Page, *, timeout_ms: int = 8000) -> bool:
    """Go to the next page of results (30 per page); False when there is none."""
    nxt = page.locator(".pagination li", has_text=re.compile(r"Next")).first
    if await page.locator(".pagination li", has_text=re.compile(r"Next")).count() == 0:
        return False
    if await nxt.evaluate("e => e.classList.contains('hidden') || e.classList.contains('disabled')"):
        return False
    before = await _first_row_name(page)
    try:
        await nxt.click(timeout=4000)
    except PlaywrightTimeout:
        return False
    for _ in range(timeout_ms // 250):
        await page.wait_for_timeout(250)
        name = await _first_row_name(page)
        if name and name != before:
            await page.evaluate("window.scrollTo(0, 0)")
            return True
    return False


async def search_results_active(page: Page) -> bool:
    tab = page.locator(SELECTED_TAB)
    return await tab.count() > 0 and "search results" in (await tab.first.inner_text()).lower()


async def wait_for_facets(page: Page, *, timeout_ms: int = 8000) -> bool:
    """Wait until the sidebar facet checkboxes have rendered after a search."""
    labels = _facet_labels(page, "Job Function")
    for _ in range(timeout_ms // 250):
        if await labels.count() > 0:
            return True
        await page.wait_for_timeout(250)
    logger.warning("Instahyre: sidebar facets did not render")
    return False


async def clear_search_chips(page: Page) -> None:
    for _ in range(20):
        remove = page.locator(SEARCH_CHIP_REMOVE)
        if await remove.count() == 0:
            return
        try:
            await remove.first.click(timeout=2000)
        except PlaywrightTimeout:
            return
        await page.wait_for_timeout(150)


async def add_search_skill(page: Page, wanted: str, *, typed: str | None = None) -> bool:
    """Type ``typed`` (default ``wanted``) into the search box and pick the option named ``wanted``.

    Only an option whose name equals ``wanted`` (ignoring case/punctuation) is accepted, so
    typing "java" never silently selects JavaScript. Returns False when no option matches.
    """
    box = page.locator(SEARCH_INPUT)
    chips_before = await page.locator(SEARCH_CHIPS).count()
    await box.click()
    await box.press_sequentially(typed or wanted, delay=40)

    want = norm(wanted)
    options = page.locator(SEARCH_OPTIONS)
    pick = -1
    for _ in range(16):  # up to ~4s for the dropdown to populate
        await page.wait_for_timeout(250)
        texts = await options.all_inner_texts()
        pick = next((i for i, t in enumerate(texts) if norm(t) == want), -1)
        if pick >= 0:
            break
    if pick < 0:
        logger.warning("Instahyre skill %r: no matching option in the dropdown", wanted)
        await box.fill("")
        return False

    await options.nth(pick).click(timeout=3000)
    await page.wait_for_timeout(300)
    if await page.locator(SEARCH_CHIPS).count() <= chips_before:
        logger.warning("Instahyre skill %r: option clicked but no chip was added", wanted)
        return False
    return True


async def run_search(page: Page, *, timeout_ms: int = 20000) -> bool:
    """Click Search and wait until the Search Results tab is showing."""
    button = page.get_by_role("button", name="Search", exact=True).first
    try:
        async with page.expect_response(lambda r: "candidate_opportunities/job_search" in r.url, timeout=timeout_ms):
            await button.click(timeout=5000)
    except PlaywrightTimeout:
        logger.warning("Instahyre: Search clicked but no job_search response")
    for _ in range(40):
        if await search_results_active(page):
            await page.wait_for_timeout(500)
            return True
        await page.wait_for_timeout(250)
    return False


async def _slider_value(page: Page) -> str:
    label = page.locator(".facets-sidebar .slider-value")
    return (await label.first.inner_text()).strip() if await label.count() > 0 else ""


async def _drag_slider_to(page: Page, notch: float) -> None:
    """Drag the experience handle to a (possibly fractional) notch on the 0..26 scale."""
    handle = page.locator(".facets-sidebar .slider-handle").first
    track = page.locator(".facets-sidebar .slider-track").first
    hb, tb = await handle.bounding_box(), await track.bounding_box()
    if not hb or not tb:
        return
    # The handle's centre runs from track.x + w/2 (notch 0) to track.x + width - w/2 (notch 26).
    span = tb["width"] - hb["width"]
    y = hb["y"] + hb["height"] / 2
    await page.mouse.move(hb["x"] + hb["width"] / 2, y)
    await page.mouse.down()
    await page.mouse.move(tb["x"] + hb["width"] / 2 + span * notch / SLIDER_MAX, y, steps=15)
    await page.mouse.up()


async def set_experience(page: Page, years: int) -> bool:
    """Drag the Experience Level slider to ``years`` and wait for the refreshed results.

    The slider is a custom control whose real state is not reachable by setting scope values
    (the label and results do not follow), so it is dragged like a user would, then verified
    against the label it displays, nudging the drop point a little if it landed on a neighbour.
    """
    years = max(0, min(int(years), SLIDER_MAX - 1))
    for nudge in (0.0, 0.3, -0.3, 0.45, -0.45):
        try:
            async with page.expect_response(lambda r: "candidate_opportunities/job_search" in r.url, timeout=8000):
                await _drag_slider_to(page, years + nudge)
        except PlaywrightTimeout:
            logger.debug("Instahyre: no job_search response after dragging experience slider")
        await page.wait_for_timeout(400)
        if await _slider_value(page) == str(years):
            return True
    logger.warning("Instahyre experience slider shows %r, wanted %d", await _slider_value(page), years)
    return False


async def select_facet_values(page: Page, heading: str, names: list[str]) -> list[str]:
    """Tick the named values of one sidebar facet; returns the names that ended up selected.

    A value is ticked from the checkbox list when it is listed there, otherwise it is typed
    into the facet's own selectize input and picked from its dropdown.
    """
    selected: list[str] = []
    for name in names:
        key = norm(_CITY_ALIASES.get(name.lower(), name)) if heading == "Location" else norm(name)
        if await _tick_listed(page, heading, key) or await _pick_from_facet_input(page, heading, name, key):
            selected.append(name)
        else:
            logger.warning("Instahyre %s facet: %r not found", heading, name)
    return selected


async def _tick_listed(page: Page, heading: str, key: str) -> bool:
    labels = _facet_labels(page, heading)
    texts = await labels.all_inner_texts()
    for i, text in enumerate(texts):
        name = _label_name(text)
        if name.lower() == "all" or norm(name) != key:
            continue
        box = labels.nth(i).locator("input[type=checkbox]")
        if await box.is_checked():
            return True
        await _click_and_wait_results(page, labels.nth(i))
        return True
    return False


async def _pick_from_facet_input(page: Page, heading: str, name: str, key: str) -> bool:
    selector = FACET_INPUTS.get(heading)
    if not selector:
        return False
    field = page.locator(selector)
    if await field.count() == 0:
        return False
    await field.click()
    await field.press_sequentially(name, delay=40)
    control = field.locator("xpath=ancestor::div[contains(@class,'selectize-control')][1]")
    options = control.locator(".selectize-dropdown .selectize-option[data-selectable]")
    pick = -1
    for _ in range(12):
        await page.wait_for_timeout(250)
        texts = await options.all_inner_texts()
        pick = next((i for i, t in enumerate(texts) if norm(_label_name(t)) == key), -1)
        if pick >= 0:
            break
    if pick < 0:
        await field.fill("")
        return False
    await _click_and_wait_results(page, options.nth(pick))
    return True
