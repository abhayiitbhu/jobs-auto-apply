from __future__ import annotations

import contextlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from . import ui
from .auth import INSTAHYRE_OPPORTUNITIES

logger = logging.getLogger("job_apply")

EMPLOYER_ROW = "div.employer-row"
ROW_WAIT_MS = 35000
ROW_POLL_MS = 250
PAGE_SETTLE_MS = 800

# Built-in fallbacks used only when config.yaml supplies nothing. Everything here
# can be overridden/extended from config (instahyre.filters.default_skills,
# .job_function_aliases, .skill_chip_values, .skill_type_queries) so the tool is
# not tied to a backend/software-engineering search.
DEFAULT_SKILLS = "java,node,python"
DEFAULT_JOB_FUNCTIONS = [
    "/api/v1/job_function/10",  # Backend Development
    "/api/v1/job_function/1",  # Full-Stack Development
    "/api/v1/job_function/76",  # Other Software Development
]

# Human-name -> Instahyre API path map covering every job function (and the broader
# job categories) Instahyre exposes via /api/v1/job_function/. Both the exact name
# (e.g. "DevOps / Cloud") and a slash/ampersand-free variant ("devops cloud") are
# accepted, case-insensitively. Raw "/api/v1/job_function/<id>" paths also work
# directly (handled in normalize_job_functions). Extend/override via config
# (instahyre.filters.job_function_aliases) for any custom naming.
JOB_FUNCTION_ALIASES: dict[str, str] = {
    # --- Convenience short aliases ---
    "backend": "/api/v1/job_function/10",
    "full stack": "/api/v1/job_function/1",
    "full-stack": "/api/v1/job_function/1",
    "fullstack": "/api/v1/job_function/1",
    "fullstack development": "/api/v1/job_function/1",
    "full stack development": "/api/v1/job_function/1",
    "software development": "/api/v1/job_category/1",
    # --- All Instahyre job functions (name -> resource_uri) ---
    "full-stack development": "/api/v1/job_function/1",
    "frontend development": "/api/v1/job_function/3",
    "project management": "/api/v1/job_function/4",
    "qa / sdet": "/api/v1/job_function/5",
    "qa sdet": "/api/v1/job_function/5",
    "ux / visual design": "/api/v1/job_function/7",
    "ux visual design": "/api/v1/job_function/7",
    "devops / cloud": "/api/v1/job_function/8",
    "devops cloud": "/api/v1/job_function/8",
    "data science / machine learning": "/api/v1/job_function/9",
    "data science machine learning": "/api/v1/job_function/9",
    "backend development": "/api/v1/job_function/10",
    "product management": "/api/v1/job_function/11",
    "engineering management": "/api/v1/job_function/12",
    "big data / dwh / etl": "/api/v1/job_function/17",
    "big data dwh etl": "/api/v1/job_function/17",
    "graphic design / animation": "/api/v1/job_function/18",
    "graphic design animation": "/api/v1/job_function/18",
    "brand management": "/api/v1/job_function/20",
    "online marketing": "/api/v1/job_function/22",
    "customer service": "/api/v1/job_function/24",
    "sales / business development": "/api/v1/job_function/25",
    "sales business development": "/api/v1/job_function/25",
    "operations management": "/api/v1/job_function/28",
    "database admin / development": "/api/v1/job_function/30",
    "database admin development": "/api/v1/job_function/30",
    "content writing": "/api/v1/job_function/31",
    "hr generalist": "/api/v1/job_function/32",
    "talent acquisition": "/api/v1/job_function/33",
    "general management / strategy": "/api/v1/job_function/34",
    "general management strategy": "/api/v1/job_function/34",
    "network administration": "/api/v1/job_function/35",
    "systems administration": "/api/v1/job_function/36",
    "it security": "/api/v1/job_function/37",
    "data analysis / business intelligence": "/api/v1/job_function/39",
    "data analysis business intelligence": "/api/v1/job_function/39",
    "accounting & taxation": "/api/v1/job_function/40",
    "accounting and taxation": "/api/v1/job_function/40",
    "seo / sem": "/api/v1/job_function/42",
    "seo sem": "/api/v1/job_function/42",
    "pr / communications": "/api/v1/job_function/43",
    "pr communications": "/api/v1/job_function/43",
    "embedded / kernel development": "/api/v1/job_function/44",
    "embedded kernel development": "/api/v1/job_function/44",
    "it management / it support": "/api/v1/job_function/57",
    "it management it support": "/api/v1/job_function/57",
    "solution architecture": "/api/v1/job_function/58",
    "mobile development": "/api/v1/job_function/60",
    "event management": "/api/v1/job_function/61",
    "photography / videography": "/api/v1/job_function/62",
    "photography videography": "/api/v1/job_function/62",
    "technical writing": "/api/v1/job_function/63",
    "technical / production support": "/api/v1/job_function/75",
    "technical production support": "/api/v1/job_function/75",
    "other software development": "/api/v1/job_function/76",
    "other design": "/api/v1/job_function/77",
    "functional consulting": "/api/v1/job_function/78",
    "presales": "/api/v1/job_function/79",
    "technical consulting": "/api/v1/job_function/80",
    "management consulting": "/api/v1/job_function/81",
    "sales support & operations": "/api/v1/job_function/82",
    "sales support and operations": "/api/v1/job_function/82",
    "architecture / interior design": "/api/v1/job_function/83",
    "architecture interior design": "/api/v1/job_function/83",
    "fashion design": "/api/v1/job_function/84",
    "advertising / creative": "/api/v1/job_function/85",
    "advertising creative": "/api/v1/job_function/85",
    "market research": "/api/v1/job_function/86",
    "data entry / mis": "/api/v1/job_function/87",
    "data entry mis": "/api/v1/job_function/87",
    "payroll & transactions": "/api/v1/job_function/88",
    "payroll and transactions": "/api/v1/job_function/88",
    "company secretary & compliance": "/api/v1/job_function/89",
    "company secretary and compliance": "/api/v1/job_function/89",
    "finance": "/api/v1/job_function/90",
    "audit & control": "/api/v1/job_function/91",
    "audit and control": "/api/v1/job_function/91",
    "hardware design and research": "/api/v1/job_function/92",
    "asic / fpga engineering": "/api/v1/job_function/93",
    "asic fpga engineering": "/api/v1/job_function/93",
    "pcb / board engineering": "/api/v1/job_function/94",
    "pcb board engineering": "/api/v1/job_function/94",
    "hardware test & validation": "/api/v1/job_function/95",
    "hardware test and validation": "/api/v1/job_function/95",
    "other hardware": "/api/v1/job_function/96",
    # --- Broader job categories (target a whole category instead of one function) ---
    "software engineering": "/api/v1/job_category/1",
    "product / project management": "/api/v1/job_category/2",
    "product project management": "/api/v1/job_category/2",
    "design and creative": "/api/v1/job_category/3",
    "sales and business": "/api/v1/job_category/5",
    "marketing": "/api/v1/job_category/6",
    "data science and analysis": "/api/v1/job_category/8",
    "it operations and support": "/api/v1/job_category/10",
    "operations": "/api/v1/job_category/11",
    "human resources": "/api/v1/job_category/12",
    "consulting": "/api/v1/job_category/22",
    "hardware engineering": "/api/v1/job_category/27",
    "accounting and finance": "/api/v1/job_category/29",
}


def _alias_key(part: str) -> str:
    return re.sub(r"\s+", " ", part.lower().replace("_", " ")).strip()


def normalize_skills(skills: str | list[str] | None, default: str = DEFAULT_SKILLS) -> str:
    if not skills:
        return default
    if isinstance(skills, str):
        return skills.strip()
    return ",".join(s.strip() for s in skills if s.strip())


def normalize_job_functions(
    values: str | list[str] | None,
    aliases: dict[str, str] | None = None,
    defaults: list[str] | None = None,
) -> list[str]:
    aliases = aliases or JOB_FUNCTION_ALIASES
    defaults = list(defaults) if defaults is not None else list(DEFAULT_JOB_FUNCTIONS)
    if not values:
        return list(defaults)
    raw_parts: list[str] = []
    raw_parts = [values] if isinstance(values, str) else [str(v).strip() for v in values if str(v).strip()]
    parts: list[str] = []
    for raw in raw_parts:
        for piece in raw.split(","):
            p = piece.strip()
            if p:
                parts.append(p)
    resolved: list[str] = []
    for part in parts:
        if part.startswith("/api/"):
            if part not in resolved:
                resolved.append(part)
            continue
        path = aliases.get(_alias_key(part))
        if path and path not in resolved:
            resolved.append(path)
        else:
            logger.warning("Unknown Instahyre job function: %s", part)
    return resolved if resolved else list(defaults)


def job_function_names_for(paths: list[str], aliases: dict[str, str] | None = None) -> list[str]:
    """One site-facing name per job-function path (the longest alias key, e.g. the full title).

    The search sidebar lists job functions by name, so each API path is translated back to a
    name. Paths with no alias (or broad ``job_category`` paths, which have no facet) yield none.
    """
    aliases = aliases or JOB_FUNCTION_ALIASES
    names: list[str] = []
    for path in paths:
        keys = [key for key, target in aliases.items() if target == path]
        if keys and (name := max(keys, key=len)) not in names:
            names.append(name)
    return names


def _as_list(value: str | list[str] | None) -> list[str]:
    if not value:
        return []
    parts = value.split(",") if isinstance(value, str) else [str(v) for v in value]
    return [p.strip() for p in parts if p.strip()]


@dataclass
class InstahyreFeedSpec:
    name: str
    matching: bool = False
    search: bool = False
    skills: str = DEFAULT_SKILLS
    years: int | None = None
    job_functions: list[str] = field(default_factory=lambda: list(DEFAULT_JOB_FUNCTIONS))
    company_size: int = 0
    job_type: int = 0
    # City facet values to tick (e.g. ["Bangalore", "Pune"]); empty = all locations.
    locations: list[str] = field(default_factory=list)
    # Site-facing names for job_functions (lowercase alias keys) - the sidebar lists
    # job functions by name, not by API path.
    job_function_names: list[str] = field(default_factory=list)
    # Platform chip mappings carried per-spec so feeds.py needs no global config.
    skill_chip_values: dict[str, str] = field(default_factory=lambda: dict(SKILL_DATA_VALUES))
    skill_type_queries: dict[str, str] = field(default_factory=lambda: dict(SKILL_TYPE_QUERY))

    @property
    def feed_key(self) -> str:
        parts = [self.name]
        if self.skills:
            parts.append(self.skills)
        if self.years is not None:
            parts.append(f"y{self.years}")
        if self.locations:
            parts.append("@" + ",".join(self.locations))
        return "|".join(parts)


def parse_feed_url(
    url: str,
    *,
    aliases: dict[str, str] | None = None,
    default_skills: str = DEFAULT_SKILLS,
    chip_values: dict[str, str] | None = None,
    type_queries: dict[str, str] | None = None,
) -> InstahyreFeedSpec:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)

    def first(key: str, default: str = "") -> str:
        vals = qs.get(key, [])
        return vals[0] if vals else default

    matching = first("matching").lower() == "true"
    search = first("search").lower() == "true"
    skills_raw = first("skills")
    skills = normalize_skills(skills_raw or None, default=default_skills)
    years_raw = first("years")
    years = int(years_raw) if years_raw.isdigit() else None
    job_functions = normalize_job_functions(first("job_functions") or None, aliases=aliases)

    if matching:
        name = "matching"
    elif search and years is not None:
        name = f"search-y{years}"
    elif search:
        name = "search"
    else:
        name = "opportunities"

    return InstahyreFeedSpec(
        name=name,
        matching=matching,
        search=search,
        skills=skills,
        years=years,
        job_functions=job_functions,
        company_size=int(first("company_size") or 0),
        job_type=int(first("job_type") or 0),
        locations=_as_list(first("location") or first("locations")),
        job_function_names=job_function_names_for(job_functions, aliases),
        skill_chip_values=dict(chip_values or SKILL_DATA_VALUES),
        skill_type_queries=dict(type_queries or SKILL_TYPE_QUERY),
    )


def parse_feed_dict(
    data: dict[str, Any],
    *,
    aliases: dict[str, str] | None = None,
    default_skills: str = DEFAULT_SKILLS,
    chip_values: dict[str, str] | None = None,
    type_queries: dict[str, str] | None = None,
) -> InstahyreFeedSpec:
    matching = bool(data.get("matching", False))
    search = bool(data.get("search", False))
    skills = "" if matching else normalize_skills(data.get("skills"), default=default_skills)
    years = data.get("years")
    years = int(years) if years is not None else None
    raw_jf = data.get("job_functions")
    job_functions = (
        normalize_job_functions(raw_jf, aliases=aliases)
        if raw_jf is not None
        else normalize_job_functions(None, aliases=aliases)
    )

    if data.get("name"):
        name = str(data["name"])
    elif matching:
        name = "matching"
    elif years is not None:
        name = f"search-y{years}"
    else:
        name = "search"

    return InstahyreFeedSpec(
        name=name,
        matching=matching,
        search=search,
        skills=skills,
        years=years,
        job_functions=job_functions,
        company_size=int(data.get("company_size", 0)),
        job_type=int(data.get("job_type", 0)),
        locations=_as_list(data.get("locations")),
        job_function_names=job_function_names_for(job_functions, aliases),
        skill_chip_values=dict(chip_values or SKILL_DATA_VALUES),
        skill_type_queries=dict(type_queries or SKILL_TYPE_QUERY),
    )


def default_search_feeds(
    *,
    default_skills: str = DEFAULT_SKILLS,
    chip_values: dict[str, str] | None = None,
    type_queries: dict[str, str] | None = None,
) -> list[InstahyreFeedSpec]:
    skills = default_skills or DEFAULT_SKILLS
    chips = dict(chip_values or SKILL_DATA_VALUES)
    queries = dict(type_queries or SKILL_TYPE_QUERY)
    return [
        InstahyreFeedSpec(
            name=f"search-y{y}",
            search=True,
            skills=skills,
            years=y,
            skill_chip_values=chips,
            skill_type_queries=queries,
        )
        for y in (3, 4, 5)
    ]


def feeds_from_config(
    *,
    search_urls: list[str] | None = None,
    feed_dicts: list[dict[str, Any]] | None = None,
    default_job_functions: list[str] | None = None,
    job_function_aliases: dict[str, str] | None = None,
    default_skills: str | None = None,
    skill_chip_values: dict[str, str] | None = None,
    skill_type_queries: dict[str, str] | None = None,
) -> list[InstahyreFeedSpec]:
    # Merge config-provided mappings over the built-in fallbacks.
    aliases = dict(JOB_FUNCTION_ALIASES)
    for key, val in (job_function_aliases or {}).items():
        aliases[_alias_key(str(key))] = str(val)
    chip_values = {**SKILL_DATA_VALUES, **{str(k).lower(): str(v) for k, v in (skill_chip_values or {}).items()}}
    type_queries = {**SKILL_TYPE_QUERY, **{str(k): str(v) for k, v in (skill_type_queries or {}).items()}}
    skills_default = default_skills or DEFAULT_SKILLS

    default_jf = normalize_job_functions(default_job_functions, aliases=aliases)
    if feed_dicts:
        specs: list[InstahyreFeedSpec] = []
        for item in feed_dicts:
            merged = dict(item)
            if not merged.get("job_functions"):
                merged["job_functions"] = default_jf
            specs.append(
                parse_feed_dict(
                    merged,
                    aliases=aliases,
                    default_skills=skills_default,
                    chip_values=chip_values,
                    type_queries=type_queries,
                )
            )
        return specs
    if search_urls:
        return [
            parse_feed_url(
                url,
                aliases=aliases,
                default_skills=skills_default,
                chip_values=chip_values,
                type_queries=type_queries,
            )
            for url in search_urls
        ]
    return default_search_feeds(
        default_skills=skills_default,
        chip_values=chip_values,
        type_queries=type_queries,
    )


async def _ui_click_matching(page: Page) -> bool:
    for pattern in (r"^matching$", r"matching jobs", r"jobs matching"):
        for role in ("link", "tab", "button"):
            el = page.get_by_role(role, name=re.compile(pattern, re.I))
            if await el.count() > 0:
                try:
                    await el.first.click(timeout=3000)
                    return True
                except PlaywrightTimeout:
                    continue
    return False


# Instahyre skill chips / dropdown use data-value (see selectize#skills).
SKILL_DATA_VALUES: dict[str, str] = {
    "java": "Java",
    "python": "Python",
    "node": "Nodejs",
    "node.js": "Nodejs",
    "nodejs": "Nodejs",
    # Instahyre's own names for the AI skills (typing "llm" only surfaces "LLMs").
    "llm": "LLMs",
    "llms": "LLMs",
    "genai": "Generative AI",
    "gen ai": "Generative AI",
    "generative ai": "Generative AI",
    "agentic": "Agentic AI",
    "agentic ai": "Agentic AI",
}

# What to type in the skills box (may differ from chip data-value).
SKILL_TYPE_QUERY: dict[str, str] = {
    "Java": "Java",
    "Python": "Python",
    "Nodejs": "nodejs",
}


def skill_entry_tokens(skills: str, chip_values: dict[str, str] | None = None) -> list[str]:
    """Instahyre selectize data-value strings, preserving the configured skill order.

    Each skill keyword maps to its chip data-value via ``chip_values`` (config-driven,
    falling back to the built-in map); unknown skills pass through as-is.
    """
    chip_values = chip_values or SKILL_DATA_VALUES
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in normalize_skills(skills).split(","):
        part = raw.strip().lower()
        if not part or part in seen:
            continue
        seen.add(part)
        tokens.append(chip_values.get(part, part))
    return tokens


def _skill_type_query(data_value: str, type_queries: dict[str, str] | None = None) -> str:
    return (type_queries or SKILL_TYPE_QUERY).get(data_value, data_value)


async def _dismiss_apply_modal(page: Page) -> None:
    modal = page.locator(".application-modal.candidate-apply-modal")
    if await modal.count() == 0:
        return
    for sel in (".application-modal-close", ".back-button-modal-close", "button.close"):
        close = modal.locator(sel).first
        if await close.count() > 0:
            try:
                if await close.is_visible():
                    await close.click(timeout=2000)
                    await page.wait_for_timeout(400)
                    return
            except Exception:
                pass
    try:
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(400)
    except Exception:
        pass


async def _ensure_opportunities_page(page: Page) -> None:
    if "opportunities" in page.url:
        return
    await page.goto(f"{INSTAHYRE_OPPORTUNITIES}?matching=true", wait_until="domcontentloaded", timeout=90000)
    await page.wait_for_timeout(PAGE_SETTLE_MS)


async def _ui_apply_search_filters(page: Page, spec: InstahyreFeedSpec) -> bool:
    """Run the feed's search through the page controls: skills, Search, then sidebar facets.

    Returns True once a Search Results list is showing. Facets that cannot be applied are
    logged and skipped rather than failing the feed - but a feed that asked for filters and
    could not apply any of them would flood the queue with unfiltered jobs, so skills failing
    entirely is treated as a failure.
    """
    await ui.clear_search_chips(page)
    added = [
        token
        for token in skill_entry_tokens(spec.skills, spec.skill_chip_values)
        if await ui.add_search_skill(page, token, typed=_skill_type_query(token, spec.skill_type_queries))
    ]
    if not added:
        logger.warning("Instahyre feed %s: none of the skills %r could be added", spec.name, spec.skills)
        return False
    if not await ui.run_search(page):
        logger.warning("Instahyre feed %s: Search Results did not appear", spec.name)
        return False
    await ui.wait_for_facets(page)

    if spec.years is not None:
        await ui.set_experience(page, spec.years)
    names = spec.job_function_names or job_function_names_for(spec.job_functions)
    if names:
        await ui.select_facet_values(page, "Job Function", names)
    if spec.locations:
        await ui.select_facet_values(page, "Location", spec.locations)

    logger.info(
        "Instahyre feed %s: skills=%s years=%s job_functions=%s locations=%s -> %s result(s)",
        spec.name,
        ",".join(added),
        spec.years,
        ",".join(names) or "all",
        ",".join(spec.locations) or "all",
        await ui.wait_for_results(page),
    )
    return True


async def _wait_for_opportunities(page: Page, *, timeout_ms: int = ROW_WAIT_MS) -> bool:
    elapsed = 0
    while elapsed < timeout_ms:
        rows = await page.locator(EMPLOYER_ROW).count()
        views = await page.locator(
            "#interested-btn:visible, button.button-interested:visible, button.btn-interested:visible"
        ).count()
        fetching = await page.locator(".page-banner .loading:visible").count()
        if rows > 0 or views > 0:
            logger.info("Employer rows loaded: %d (%d view buttons)", rows, views)
            return True
        if fetching == 0 and elapsed > 5000:
            no_results = await page.get_by_text(re.compile(r"no result found", re.I)).count()
            if no_results > 0:
                logger.warning("Instahyre search returned no results")
                return False
        await page.wait_for_timeout(ROW_POLL_MS)
        elapsed += ROW_POLL_MS
    logger.warning("No employer rows visible yet on %s", page.url)
    return False


async def activate_feed(page: Page, spec: InstahyreFeedSpec) -> str | None:
    """Open the feed; returns its key, or None when its filters could not be applied/it is empty."""
    logger.info(
        "Instahyre activating feed: %s (job_functions=%s, skills=%s, years=%s)",
        spec.name,
        ",".join(spec.job_functions),
        spec.skills,
        spec.years,
    )

    await _dismiss_apply_modal(page)
    await _ensure_opportunities_page(page)

    if spec.matching:
        await page.goto(f"{INSTAHYRE_OPPORTUNITIES}?matching=true", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(PAGE_SETTLE_MS)
        await _ui_click_matching(page)
    else:
        await page.goto(f"{INSTAHYRE_OPPORTUNITIES}?matching=true", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(PAGE_SETTLE_MS)
        applied = await _ui_apply_search_filters(page, spec)
        if not applied:
            logger.info("Instahyre filters not applied for %s — reloading page and retrying once", spec.name)
            await page.goto(f"{INSTAHYRE_OPPORTUNITIES}?matching=true", wait_until="domcontentloaded", timeout=90000)
            await page.wait_for_timeout(PAGE_SETTLE_MS * 2)
            applied = await _ui_apply_search_filters(page, spec)
        if not applied:
            # Never fall through to the unfiltered matching page under a search feed's name:
            # its jobs would be applied to as if they matched this feed's filters.
            logger.warning("Instahyre search filters did not apply for %s — skipping this feed", spec.name)
            return None
        if await ui.wait_for_results(page) == 0:
            logger.info("Instahyre feed %s has no results — nothing to apply to", spec.name)
            return None

    await _wait_for_opportunities(page)

    row_count = await page.locator(EMPLOYER_ROW).count()
    logger.info("Instahyre feed ready (%s): %d rows, url=%s", spec.name, row_count, page.url)
    return spec.feed_key
