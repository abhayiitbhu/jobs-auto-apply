"""Recognise Greenhouse, Lever and Ashby job and board links, and guess board slugs from names."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

KINDS = ("greenhouse", "lever", "ashby")

_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+", re.I)
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# Path parts that are site pages, not a company board.
_NOT_SLUGS = {"embed", "v1", "api", "jobs", "job_app", "posting-api", "static", "assets"}


@dataclass(frozen=True)
class AtsRef:
    kind: str  # greenhouse | lever | ashby
    slug: str  # the company's board token
    job_id: str = ""  # empty for a link to the whole board

    @property
    def company_key(self) -> str:
        return f"{self.kind}:{self.slug.lower()}"


def _slug(part: str) -> str:
    return part if _SLUG_RE.match(part) and part.lower() not in _NOT_SLUGS else ""


def parse_ats_url(url: str) -> AtsRef | None:
    """The board (and job, if any) a Greenhouse, Lever or Ashby URL points at."""
    try:
        parsed = urlparse(html.unescape(url.strip()).rstrip(".,;"))
    except ValueError:
        return None
    host = parsed.netloc.lower().split(":")[0]
    parts = [p for p in parsed.path.split("/") if p]
    query = parse_qs(parsed.query)

    if host.endswith("greenhouse.io"):
        if "for" in query:  # boards.greenhouse.io/embed/job_app?for=<slug>&token=<id>
            slug = _slug(query["for"][0])
            return AtsRef("greenhouse", slug, (query.get("token") or [""])[0]) if slug else None
        if not parts or not (host.startswith("boards") or host.startswith("job-boards")):
            return None
        slug = _slug(parts[0])
        if not slug:
            return None
        job_id = parts[2] if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit() else ""
        return AtsRef("greenhouse", slug, job_id)

    if host in ("jobs.lever.co", "jobs.eu.lever.co"):
        if not parts or not _slug(parts[0]):
            return None
        job_id = parts[1] if len(parts) >= 2 and re.fullmatch(r"[0-9a-f-]{36}", parts[1]) else ""
        return AtsRef("lever", parts[0], job_id)

    if host == "jobs.ashbyhq.com":
        if not parts or not _slug(parts[0]):
            return None
        job_id = parts[1] if len(parts) >= 2 and re.fullmatch(r"[0-9a-f-]{36}", parts[1]) else ""
        return AtsRef("ashby", parts[0], job_id)
    return None


def find_ats_refs(text: str) -> list[AtsRef]:
    """Every ATS link in a piece of text or HTML, first occurrence order, no repeats."""
    seen: dict[tuple[str, str, str], AtsRef] = {}
    for match in _URL_RE.finditer(html.unescape(text or "")):
        ref = parse_ats_url(match.group(0))
        if ref:
            seen.setdefault((ref.kind, ref.slug.lower(), ref.job_id), ref)
    return list(seen.values())


def parse_company_seed(seed: str) -> AtsRef | None:
    """A config seed: ``greenhouse:gitlab`` or any Greenhouse, Lever or Ashby URL."""
    seed = seed.strip()
    if "://" in seed:
        ref = parse_ats_url(seed)
        return AtsRef(ref.kind, ref.slug) if ref else None
    kind, _, slug = seed.partition(":")
    kind = kind.strip().lower()
    slug = slug.strip()
    return AtsRef(kind, slug) if kind in KINDS and _slug(slug) else None


_SUFFIXES = re.compile(r"\b(inc|llc|ltd|limited|gmbh|corp|corporation|co|technologies|labs|hq|ai|io)\b\.?$", re.I)


def slug_candidates(company: str) -> list[str]:
    """Board tokens a company is likely to use: "Acme Labs, Inc." -> acmelabs, acme-labs, acme."""
    name = re.sub(r"\(.*?\)", " ", company or "").strip().lower()
    name = re.sub(r"[,.]+", " ", name)
    words = re.findall(r"[a-z0-9]+", name)
    if not words:
        return []
    out = ["".join(words), "-".join(words)]
    trimmed = list(words)
    while len(trimmed) > 1 and _SUFFIXES.fullmatch(trimmed[-1]):
        trimmed.pop()
        out += ["".join(trimmed), "-".join(trimmed)]
    return list(dict.fromkeys(s for s in out if len(s) >= 2))


def same_company(a: str, b: str) -> bool:
    """Loose name match: "Acme, Inc." and "acme" are the same company."""

    def norm(s: str) -> str:
        words = re.findall(r"[a-z0-9]+", (s or "").lower())
        while len(words) > 1 and _SUFFIXES.fullmatch(words[-1]):
            words.pop()
        return "".join(words)

    na, nb = norm(a), norm(b)
    return bool(na) and bool(nb) and (na == nb or na.startswith(nb) or nb.startswith(na))
