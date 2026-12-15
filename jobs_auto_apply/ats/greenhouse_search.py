"""Find Greenhouse jobs by keyword through the signed-in search on my.greenhouse.io.

Each query is searched twice: in your countries with every work type (remote, hybrid, in
person), and worldwide for remote jobs. The search only says which jobs exist; each job is then
read from the public job-board API and goes through the same checks and form as any other ATS job.

The search needs a login. ``import-chrome-cookies greenhouse`` copies it from Chrome into
``data/sessions/greenhouse.json``; it is only ever sent to my.greenhouse.io.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..config import AppConfig
from ..utils import JobListing, should_skip_company
from .boards import greenhouse_jobs
from .discover import title_wanted
from .http import FetchError, get_json

logger = logging.getLogger("job_apply")

SOURCE_NAME = "mygreenhouse"
SESSION_NAME = "greenhouse"
COOKIE_DOMAIN = "greenhouse.io"

_HOST = "my.greenhouse.io"
_SEARCH = f"https://{_HOST}/jobs/search"
_REFRESH = timedelta(hours=3)  # search results are reused this long; the job itself is read every run
_PAGE_DELAY_SECONDS = 1.0
_RATE_LIMIT_PAUSE_SECONDS = 30.0
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
)
# "Boston, MA", "England, GB": a city or region. Countries come as "India", "United States".
_CITY_RE = re.compile(r",\s*[A-Z0-9]{2,3}$")


class LoginNeeded(Exception):
    """No my.greenhouse.io login is saved, or it has expired."""


class _NoRedirect(HTTPRedirectHandler):
    """Report a redirect (usually to the sign-in page) instead of following it with the cookie."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def _cookie_header(config: AppConfig) -> str:
    try:
        state = json.loads((config.auth_sessions_dir / f"{SESSION_NAME}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LoginNeeded("no saved login") from exc
    pairs = [
        f"{c['name']}={c['value']}"
        for c in state.get("cookies") or []
        if c["domain"] == _HOST or (c["domain"].startswith(".") and _HOST.endswith(c["domain"]))
    ]
    if not pairs:
        raise LoginNeeded("no saved login")
    return "; ".join(pairs)


def _get(url: str, headers: dict[str, str]) -> str:
    try:
        with build_opener(_NoRedirect).open(Request(url, headers=headers), timeout=30) as response:
            return response.read().decode("utf-8", "replace")
    except HTTPError as exc:
        if exc.code in (401, 406) or "sign_in" in str(exc.headers.get("Location") or ""):
            raise LoginNeeded("login expired") from exc
        raise FetchError(f"HTTP {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise FetchError(str(exc)) from exc


def page_version(markup: str) -> str:
    """The site build the JSON requests must name (Inertia refuses any other)."""
    match = re.search(r'data-page="([^"]+)"', markup)
    try:
        return str(json.loads(html.unescape(match.group(1))).get("version") or "") if match else ""
    except ValueError:
        return ""


def search_scopes(config: AppConfig) -> list[tuple[str, list[tuple[str, str]]]]:
    """(country name, URL parameters) per search; the name is empty for the worldwide remote one."""
    scopes = []
    for entry in config.ats.greenhouse_countries:  # "India:IN"
        name, _, code = entry.partition(":")
        if not name.strip() or not code.strip():
            logger.warning('ats.greenhouse_countries: write it as "India:IN", not %r', entry)
            continue
        params = [
            ("location", name.strip()),
            ("location_type", "country"),
            ("country_short_name", code.strip().upper()),
        ]
        scopes.append((name.strip(), params))
    scopes.append(("", [("work_type[]", "remote")]))
    return scopes


def _date_filter(max_age_days: int) -> list[tuple[str, str]]:
    """The narrowest date filter the site offers that still covers ``max_age_days``."""
    for days, value in ((1, "past_day"), (5, "past_five_days"), (10, "past_ten_days"), (30, "past_thirty_days")):
        if 0 < max_age_days <= days:
            return [("date_posted", value)]
    return []


def find_posts(config: AppConfig) -> list[dict[str, Any]]:
    """Every search result once, with ``scopes``: the searches (country names, or "") that found it."""
    base = {"User-Agent": _USER_AGENT, "Cookie": _cookie_header(config)}
    # Without a query the site redirects to your last search.
    version = page_version(_get(f"{_SEARCH}?query=engineer", {**base, "Accept": "text/html"}))
    headers = {
        **base,
        "Accept": "text/html, application/xhtml+xml",
        "X-Requested-With": "XMLHttpRequest",
        "X-Inertia": "true",
        "X-Inertia-Version": version,
        "X-Inertia-Partial-Component": "jobs",
        "X-Inertia-Partial-Data": "page,moreResultsAvailable,jobPosts",
    }
    found: dict[str, dict[str, Any]] = {}
    for query in config.ats.greenhouse_queries:
        for country, scope in search_scopes(config):
            for page in range(1, config.ats.greenhouse_pages + 1):
                params = [("query", query), *scope, *_date_filter(config.ats.max_age_days), ("page", str(page))]
                try:
                    props = json.loads(_get(f"{_SEARCH}?{urlencode(params)}", headers))["props"]
                    posts = props["jobPosts"]
                except (FetchError, ValueError, KeyError, TypeError) as exc:
                    logger.warning("Greenhouse search %r page %d unreadable: %s", query, page, exc)
                    if "429" in str(exc):  # asked to slow down
                        time.sleep(_RATE_LIMIT_PAUSE_SECONDS)
                    break
                for post in posts or []:
                    key = f"{post.get('urlToken')}/{post.get('id')}"
                    entry = found.setdefault(
                        key,
                        {
                            "slug": str(post.get("urlToken") or ""),
                            "id": str(post.get("id") or ""),
                            "title": str(post.get("title") or "").strip(),
                            "company": str(post.get("companyName") or "").strip(),
                            "locations": [str(x) for x in post.get("locations") or []],
                            "work_type": str(post.get("workType") or ""),
                            "pay": str(post.get("payRanges") or ""),
                            "applied": bool(post.get("appliedAt")),
                            "scopes": [],
                        },
                    )
                    if country not in entry["scopes"]:
                        entry["scopes"].append(country)
                time.sleep(_PAGE_DELAY_SECONDS)
                if not posts or not props.get("moreResultsAvailable"):
                    break
    return list(found.values())


def post_wanted(config: AppConfig, post: dict[str, Any]) -> bool:
    """Cheap checks on the search result, before the job itself is read."""
    if not post["slug"] or not post["id"] or post["applied"]:
        return False
    if not title_wanted(config, post["title"]) or should_skip_company(post["company"], config.profile.skip_companies):
        return False
    if any(post["scopes"]):
        return True
    # Found only by the worldwide remote search: "Remote, Boston, MA" is remote within that place.
    return not post["locations"] or not all(_CITY_RE.search(x) for x in post["locations"])


def to_listing(post: dict[str, Any], payload: dict[str, Any]) -> JobListing | None:
    """The job as the board API gives it, with the location and work type the search knows."""
    found = greenhouse_jobs({"jobs": [payload]}, post["slug"], post["company"])
    if not found:
        return None
    job = found[0]
    # The board often says only "Remote" or an office name; the country decides who may apply.
    location = str(job.meta.get("location") or "")
    countries = [c for c in post["scopes"] if c]
    places = countries or post["locations"]
    extra = [p for p in places if p.lower() not in location.lower()]
    job.meta["location"] = " / ".join(x for x in [location, *extra] if x)
    if post["work_type"]:
        job.meta["remote"] = post["work_type"] == "remote"
        job.meta["work_type"] = post["work_type"]
    if post["pay"]:
        job.meta["listed_salary"] = post["pay"]
    job.meta["found_via"] = SOURCE_NAME
    return job


def _read_job(post: dict[str, Any]) -> JobListing | None:
    payload = get_json(f"https://boards-api.greenhouse.io/v1/boards/{post['slug']}/jobs/{post['id']}")
    return to_listing(post, payload) if isinstance(payload, dict) else None


def _cached_posts(config: AppConfig, store: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    settings = config.ats
    asked = [
        settings.greenhouse_queries,
        settings.greenhouse_countries,
        settings.greenhouse_pages,
        settings.max_age_days,
    ]
    saved = store.get("greenhouse_search") or {}
    if saved.get("asked") == asked and now - datetime.fromisoformat(saved["at"]) < _REFRESH:
        return saved["posts"]
    posts = find_posts(config)
    if posts:  # an empty result is more likely a hiccup than the truth: ask again next run
        store["greenhouse_search"] = {"asked": asked, "at": now.isoformat(), "posts": posts}
    return posts


def search_jobs(config: AppConfig, store: dict[str, Any], now: datetime | None = None) -> list[JobListing]:
    """Jobs found on my.greenhouse.io; none (with a log line) when it is off or not signed in."""
    if SOURCE_NAME not in config.ats.sources or not config.ats.greenhouse_queries:
        return []
    try:
        posts = _cached_posts(config, store, now or datetime.now(UTC))
    except LoginNeeded as exc:
        logger.warning(
            "Greenhouse search skipped (%s): sign in to my.greenhouse.io in Chrome, "
            "then run: python main.py import-chrome-cookies greenhouse",
            exc,
        )
        return []
    except FetchError as exc:
        logger.warning("Greenhouse search unreachable this run: %s", exc)
        return []
    wanted = [post for post in posts if post_wanted(config, post)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [job for job in pool.map(_read_job, wanted) if job]
    logger.info(
        "Greenhouse search: %d job(s) found, %d fit title and place, %d read", len(posts), len(wanted), len(jobs)
    )
    return jobs
