"""Find companies hiring on Greenhouse, Lever or Ashby.

Sources:

* ``hn``        - the latest "Ask HN: Who is hiring?" thread. ATS links in a post name the
                  board directly. Remote posts with no ATS link go to the apply-by-hand list.
* ``himalayas`` - the Himalayas remote-jobs feed. It links to its own pages, so only the
                  company names are used, then checked against the ATS APIs.
* ``remoteok``  - the RemoteOK feed, used the same way.

Known boards live in ``data/ats_companies.json``. A company name that was checked is not
checked again for ``_RECHECK`` days, whether or not a board was found.
"""

from __future__ import annotations

import html
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..config import AppConfig
from ..role_filter import role_filter_kwargs, should_skip_role
from .boards import fetch_board, greenhouse_board_name, html_to_text
from .http import FetchError, get_json, page_title
from .links import AtsRef, find_ats_refs, parse_company_seed, same_company, slug_candidates
from .manual import add_manual

logger = logging.getLogger("job_apply")

_RECHECK = timedelta(days=30)
_REDISCOVER = timedelta(hours=6)  # sources are read at most this often; boards are read every run
_HN_SEARCH = "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=10"
_HN_ITEM = "https://hn.algolia.com/api/v1/items/{id}"
_REMOTE_RE = re.compile(r"\bremote\b", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Posts not worth a hand-written application from India: US-only roles, internships, co-founder asks.
# Part-time, contract and freelance work is welcome.
_LEAD_NOISE_RE = re.compile(
    r"\b(us|u\.s\.|usa|united states|north america|americas|us\s*/\s*canada|us or canada)[- ]only\b"
    r"|remote \((us|usa|u\.s\.|us/canada|north america|americas)\)"
    r"|work authori[sz]ation required|no (visa )?sponsorship"
    r"|\bintern(ship)?\b|co-?founder",
    re.I,
)
_ROLE_NOUN_RE = re.compile(
    r"\b(engineer|developer|architect|programmer|swe|sde|scientist|lead|head of engineering|cto)\b", re.I
)
_BODY_REMOTE_RE = re.compile(r"\bremote\b|\bwork from home\b|\bwfh\b|\banywhere\b|\bindia\b", re.I)
_BODY_NOT_REMOTE_RE = re.compile(
    r"\bno remote\b|\bnot remote\b|remote[^.\n]{0,25}\bnot (?:available|possible|offered|supported)"
    r"|\b(?:on-?site|in[- ]office|in[- ]person)\s+only\b",
    re.I,
)
_HEADER_NOT_REMOTE_RE = re.compile(r"\bon-?site\b|\bin[- ]person\b|\bhybrid\b|\bin[- ]office\b", re.I)
_CLOSED_RE = re.compile(
    r"\b(?:applications? (?:are )?closed|closed:|no longer (?:accepting|hiring)|position filled)\b", re.I
)
_BAD_ROLE_PIECE_RE = re.compile(r"http|currently|looking|hiring|we\b|you\b|\bour\b|^(?:hi|hello)\b", re.I)
_lock = threading.Lock()


# ------------------------------------------------------------------------ store


def store_path(base_dir: Path) -> Path:
    return Path(base_dir) / "data" / "ats_companies.json"


def load_store(base_dir: Path) -> dict[str, Any]:
    path = store_path(base_dir)
    data: dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("boards", {})
    data.setdefault("checked", {})
    return data


def save_store(base_dir: Path, data: dict[str, Any]) -> None:
    path = store_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def add_board(data: dict[str, Any], ref: AtsRef, *, name: str, source: str) -> bool:
    key = ref.company_key
    if key in data["boards"]:
        return False
    data["boards"][key] = {
        "kind": ref.kind,
        "slug": ref.slug,
        "name": name,
        "source": source,
        "found_at": datetime.now(UTC).isoformat(),
    }
    return True


def _name_key(name: str) -> str:
    return "".join(re.findall(r"[a-z0-9]+", name.lower()))


# ------------------------------------------------------------------------ helpers


def title_wanted(config: AppConfig, title: str) -> bool:
    skip, _ = should_skip_role(title, **role_filter_kwargs(config.profile))
    return not skip


def probe_company(name: str) -> AtsRef | None:
    """The Greenhouse, Ashby or Lever board a company name points at, if any."""
    candidates = slug_candidates(name)
    for slug in candidates:
        board_name = greenhouse_board_name(slug)
        if board_name and same_company(board_name, name):
            return AtsRef("greenhouse", slug)
    # Lever and Ashby APIs carry no company name: check the board page's title instead.
    pages = {"ashby": "https://jobs.ashbyhq.com/{}", "lever": "https://jobs.lever.co/{}"}
    for slug in candidates:
        for kind in ("ashby", "lever"):
            if not fetch_board(kind, slug):
                continue
            title = re.sub(r"\s+jobs\s*$", "", page_title(pages[kind].format(slug)) or "", flags=re.I)
            if same_company(title, name):
                return AtsRef(kind, slug)
    return None


def _probe(name: str) -> AtsRef | None | FetchError:
    """``probe_company``, with a board that could not be read this time returned, not raised."""
    try:
        return probe_company(name)
    except FetchError as exc:
        return exc


# ------------------------------------------------------------------------ sources


def _hn_thread_id() -> str | None:
    payload = get_json(_HN_SEARCH) or {}
    for hit in payload.get("hits") or []:
        if "who is hiring" in str(hit.get("title") or "").lower():
            return str(hit.get("objectID"))
    return None


def hn_header(text: str) -> tuple[str, str]:
    """(company, first line) of a Who-is-hiring post: "Acme | Backend Engineer | REMOTE"."""
    first = html_to_text(text).split("\n", 1)[0].strip()
    company = first.split("|", 1)[0].strip() if "|" in first else ""
    company = re.sub(r"\s*\(.*?\)\s*", " ", company).strip()
    return company[:80], first[:200]


def body_role(config: AppConfig, text: str) -> str:
    """First role named in a post body (a short line or | , ; / piece) that the role filter wants; "" if none."""
    for line in text.split("\n")[:40]:
        for piece in re.split(r"\||,|;|/|\s+-\s+|\s+and\s+|\s+or\s+", line):
            piece = re.sub(r"\s*\([^)]*\)?", "", piece).strip(" .:*-\u2022")
            if (
                3 < len(piece) <= 70
                and piece[:1].isupper()
                and len(piece.split()) <= 7
                and not _BAD_ROLE_PIECE_RE.search(piece)
                and _ROLE_NOUN_RE.search(piece)
                and title_wanted(config, piece)
            ):
                return piece
    return ""


def body_remote_ok(plain: str) -> bool:
    """True when the post body offers remote work (or India) and is not limited to a region you are not in."""
    from .hn_email import _ONLY_ELSEWHERE

    head = plain[:1200]
    if _CLOSED_RE.search(plain[:400]):
        return False
    if not _BODY_REMOTE_RE.search(head) or _BODY_NOT_REMOTE_RE.search(head):
        return False
    return not (_LEAD_NOISE_RE.search(head) or _ONLY_ELSEWHERE.search(head))


def from_hn(config: AppConfig) -> tuple[list[tuple[AtsRef, str]], int]:
    """ATS boards linked from the latest thread, and how many posts went to the apply-by-hand list."""
    thread = _hn_thread_id()
    if not thread:
        logger.info("HN: no Who is hiring thread found")
        return [], 0
    payload = get_json(_HN_ITEM.format(id=thread), timeout=60) or {}
    refs: list[tuple[AtsRef, str]] = []
    leads = 0
    for post in payload.get("children") or []:
        text = str(post.get("text") or "")
        if not text:
            continue
        company, header = hn_header(text)
        found = find_ats_refs(text)
        if found:
            refs.extend((AtsRef(ref.kind, ref.slug), company) for ref in found)
            continue
        plain = html_to_text(text)
        if _LEAD_NOISE_RE.search(header):
            continue
        if not _REMOTE_RE.search(header) and (_HEADER_NOT_REMOTE_RE.search(header) or not body_remote_ok(plain)):
            continue
        rest = header.split("|", 1)[-1]
        if not (title_wanted(config, header) and _ROLE_NOUN_RE.search(rest)):
            # Header names no wanted role: look through the whole post.
            role = body_role(config, plain)
            if role:
                header = f"{header} | {role}"[:260]
            elif not title_wanted(config, header):
                continue
        emails = sorted(set(_EMAIL_RE.findall(plain)))
        added = add_manual(
            config.base_dir,
            key=f"hn:{post.get('id')}",
            url=f"https://news.ycombinator.com/item?id={post.get('id')}",
            title=header,
            company=company or "HN post",
            reason="HN post, no ATS link",
            source="hn",
            note=("Email: " + ", ".join(emails[:3])) if emails else html.unescape(plain[:300]),
        )
        leads += int(added)
    logger.info("HN: %d ATS link(s), %d new apply-by-hand post(s) in thread %s", len(refs), leads, thread)
    return refs, leads


def from_himalayas(config: AppConfig) -> list[str]:
    names: list[str] = []
    cursor = ""
    for _ in range(max(0, config.ats.himalayas_pages)):
        url = "https://himalayas.app/jobs/api?limit=20" + (f"&cursor={cursor}" if cursor else "")
        payload = get_json(url) or {}
        for job in payload.get("jobs") or []:
            if title_wanted(config, str(job.get("title") or "")) and job.get("companyName"):
                names.append(str(job["companyName"]))
        cursor = str(payload.get("nextCursor") or "")
        if not cursor:
            break
    return names


def from_remoteok(config: AppConfig) -> list[str]:
    payload = get_json("https://remoteok.com/api") or []
    return [
        str(item["company"])
        for item in payload
        if isinstance(item, dict)
        and item.get("company")
        and item.get("position")
        and title_wanted(config, str(item["position"]))
    ]


# ------------------------------------------------------------------------ run


def discover(config: AppConfig) -> dict[str, Any]:
    """Refresh the board store from config seeds and every enabled source; returns the store."""
    with _lock:
        data = load_store(config.base_dir)
        added = 0
        for seed in config.ats.companies:
            ref = parse_company_seed(seed)
            if ref:
                added += add_board(data, ref, name="", source="config")
            else:
                logger.warning("ats.companies: not a Greenhouse/Lever/Ashby board: %s", seed)

        now = datetime.now(UTC)
        last = data.get("last_discovery")
        fresh = bool(last) and now - datetime.fromisoformat(last) < _REDISCOVER
        sources = set() if fresh else set(config.ats.sources)
        found_any = False  # a source that could not be read must not hold off the next try for hours
        if "hn" in sources:
            refs, leads = from_hn(config)
            found_any = found_any or bool(refs or leads)
            for ref, name in refs:
                added += add_board(data, ref, name=name, source="hn")

        names: list[tuple[str, str]] = []
        if "himalayas" in sources:
            names += [(n, "himalayas") for n in from_himalayas(config)]
        if "remoteok" in sources:
            names += [(n, "remoteok") for n in from_remoteok(config)]
        if found_any or names:
            data["last_discovery"] = now.isoformat()

        known = {_name_key(b.get("name") or "") for b in data["boards"].values()} - {""}
        to_check: dict[str, tuple[str, str]] = {}
        for name, source in names:
            key = _name_key(name)
            if not key or key in known or key in to_check:
                continue
            checked = data["checked"].get(key)
            if checked and now - datetime.fromisoformat(checked) < _RECHECK:
                continue
            to_check[key] = (name, source)
        batch = list(to_check.items())[: max(0, config.ats.max_new_probes)]
        if batch:
            with ThreadPoolExecutor(max_workers=8) as pool:
                found = list(pool.map(lambda item: _probe(item[1][0]), batch))
            for (key, (name, source)), ref in zip(batch, found, strict=True):
                if isinstance(ref, FetchError):  # rate limit or network: try this name again next run
                    logger.debug("ATS probe of %s failed this run: %s", name, ref)
                    continue
                data["checked"][key] = now.isoformat()
                if ref:
                    added += add_board(data, ref, name=name, source=source)
        save_store(config.base_dir, data)
    logger.info(
        "ATS discovery: %d company board(s) known, %d new; checked %d of %d new company name(s)",
        len(data["boards"]),
        added,
        len(batch),
        len(to_check),
    )
    return data
