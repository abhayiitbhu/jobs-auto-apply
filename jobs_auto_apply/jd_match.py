"""Score a job description against the resume with local embeddings.

Title rules (``role_filter``) only see the title; this gate reads the JD. Resume and JD are
cut into short chunks (MiniLM truncates long input), each JD chunk is matched to its closest
resume chunk, and the score is the mean of the better half - so company blurb, perks and
legal boilerplate do not drag a good job down.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from .config import AppConfig
from .embeddings import get_embeddings

logger = logging.getLogger("job_apply")

EmbedFn = Callable[[list[str]], list[list[float]]]

_CHUNK_WORDS = 100
_MIN_JD_WORDS = 40  # shorter than this is a failed scrape, not a job description
DEFAULT_SKILL_WEIGHT = 2.0  # a core skill without an entry in profile.skill_weights
_SKILL_SCALE = 5.0  # weight named by the JD at which the skill half reaches 63%; it never quite fills
_ALIASES = {
    "generative ai": ("genai", "gen ai"),
    "llm": ("large language model",),
    "ai agents": ("agentic", "ai agent"),
    "kubernetes": ("k8s",),
}


def skills_in(jd: str, skills: list[str]) -> list[str]:
    """The candidate's skills that the JD names, as whole words (plural allowed)."""
    found = []
    for skill in skills:
        names = (skill, *_ALIASES.get(skill.lower(), ()))
        if any(re.search(rf"(?<![A-Za-z]){re.escape(n)}s?(?![A-Za-z])", jd or "", re.I) for n in names):
            found.append(skill)
    return found


def chunk_words(text: str, *, size: int = _CHUNK_WORDS) -> list[str]:
    words = (text or "").split()
    return [" ".join(words[i : i + size]) for i in range(0, len(words), size)]


def _unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm else vector


def skill_score(jd: str, skills: list[str], weights: dict[str, float] | None = None) -> float:
    """0-1 for the candidate's skills a JD names, the telling ones (high weight) counting most.

    Each further skill adds less, with no point where a few matches earn full marks: a DevOps ad
    naming Python, Docker and Kubernetes must not score like one asking for LLM and RAG work.
    """
    by_name = {name.lower(): float(weight) for name, weight in (weights or {}).items()}
    total = sum(by_name.get(skill.lower(), DEFAULT_SKILL_WEIGHT) for skill in skills_in(jd, skills))
    return 1 - math.exp(-total / _SKILL_SCALE)


def score_jd(
    jd: str,
    resume: str,
    embed: EmbedFn,
    skills: list[str] | None = None,
    weights: dict[str, float] | None = None,
) -> float | None:
    """How well a JD fits (roughly 0-1), or None when it cannot be judged.

    With ``skills``, half the score is embedding similarity and half is ``skill_score``
    for the skills the JD names: similarity alone ranks a sales ad close to a real engineering one.
    """
    if len((jd or "").split()) < _MIN_JD_WORDS or not (resume or "").strip():
        return None
    resume_vectors = [_unit(v) for v in embed(chunk_words(resume))]
    best = sorted(
        (
            max(sum(a * b for a, b in zip(v, r, strict=True)) for r in resume_vectors)
            for v in map(_unit, embed(chunk_words(jd)))
        ),
        reverse=True,
    )
    top = best[: max(1, (len(best) + 1) // 2)]
    similarity = sum(top) / len(top)
    if not skills:
        return similarity
    return (similarity + skill_score(jd, skills, weights)) / 2


@lru_cache(maxsize=4)
def _resume_text(path: str, mtime: float) -> str:
    from pypdf import PdfReader

    return " ".join(page.extract_text() or "" for page in PdfReader(path).pages)


def resume_jd_score(config: AppConfig, jd: str) -> float | None:
    """This JD's fit against the resume, or None when the JD, resume or model is unavailable."""
    model = get_embeddings(config.llm.embeddings_model)
    if not model:
        return None
    path = config.resume_path
    resume = _resume_text(str(path), path.stat().st_mtime)
    return score_jd(jd, resume, model.embed_documents, config.profile.core_skills, config.profile.skill_weights)


SPONSOR_BONUS = 0.05  # score lift for a job that offers visa sponsorship or relocation
TITLE_BONUS = 0.10  # score lift for a job titled with the candidate's stack or a target role


def title_bonus(config: AppConfig, title: str) -> float:
    """``TITLE_BONUS`` when the title names a telling core skill (weight 1.5+), a target role
    or "Backend". The JD embedding underrates short, generic ads for exactly the right job
    ("Sr Java Developer" scored 0.50); infra-only words (AWS, Docker) earn nothing."""
    profile = getattr(config, "profile", None)
    if profile is None or not title:
        return 0.0
    weights = {k.lower(): v for k, v in (getattr(profile, "skill_weights", None) or {}).items()}
    skills = getattr(profile, "core_skills", None) or []
    telling = [s for s in skills if weights.get(s.lower(), DEFAULT_SKILL_WEIGHT) >= 1.5]
    names = [*telling, *(getattr(profile, "target_roles", None) or []), "Backend"]
    return TITLE_BONUS if skills_in(title or "", names) else 0.0


_FOREIGN = r"(?:the )?(?:united states|u\.?s\.?a?\.?|uk|united kingdom|eu|european union|canada|australia)"
_NO_SPONSORSHIP = re.compile(
    r"\b(?:unable|not able|not in a position|cannot|can ?not|can't|will not|won't|do not|don't|does not|doesn't)"
    r"(?: to)?(?: currently)?(?: be able to)?(?: (?:offer|provide|support|consider)(?:ing)?)?(?: to)?"
    r"(?: (?:any|visa|work|employment|h-?1b))* sponsor"
    r"|\bno (?:visa |work )?sponsorship"
    r"|\bsponsorship (?:is |will |can )?(?:not|isn't|cannot) (?:be )?(?:provided|offered|available|supported|possible)"
    r"|\bnot eligible for (?:\w+ ){0,2}sponsorship"
    r"|\bsponsorship (?:is )?(?:not |un)available"
    # "Visa sponsorship: No", "Sponsorship - not available"
    r"|\bsponsorship\s*[:\-\u2013]\s*(?:no|none|not (?:available|offered|provided)|unavailable|n/?a)\b"
    r"|\b(?:does not|doesn't|will not|won't|cannot|do not) (?:offer|provide) (?:visa |work )?sponsorship"
    r"|\bwithout (?:the need for |requiring |needing )?(?:visa |work )?sponsorship"
    r"|\b(?:u\.?s\.?|us|uk|eu|canadian|australian) citizens? only"
    rf"|\b(?:must|need to) be (?:legally )?(?:authori[sz]ed|eligible) to work in {_FOREIGN}\b",
    re.I,
)
_OFFERS_SPONSORSHIP = re.compile(
    r"\b(?:offer(?:s|ing)?|provid(?:e|es|ing)|includ(?:e|es|ing)) (?:\w+ ){0,2}(?:visa |work )sponsorship"
    r"|\bvisa sponsorship (?:is )?(?:offered|provided|included)"
    r"|\bvisa sponsorship\s*[:\-\u2013]\s*yes\b"
    r"|\bsponsorship (?:is )?available"
    r"|\bwe (?:will |can |do )?sponsor"
    r"|\brelocation (?:support|package|assistance|bonus|help|allowance)",
    re.I,
)


def sponsorship_signal(jd: str) -> str | None:
    """``"none"`` when the JD rules out visa sponsorship for a foreign role, ``"offered"`` when it
    offers sponsorship or relocation help, else None. A refusal wins over an offer in the same JD."""
    text = jd or ""
    if _NO_SPONSORSHIP.search(text):
        return "none"
    if _OFFERS_SPONSORSHIP.search(text):
        return "offered"
    return None


# Countries and regions a remote job can be limited to, besides those ``job_country`` knows.
_FOREIGN_REGION = re.compile(
    r"\b(?:emea|europe|european union|eu|latam|latin america|(?:north|south) america|americas|australia|new zealand"
    r"|anz|ireland|poland|spain|portugal|france|italy|switzerland|austria|belgium|sweden|norway|denmark|finland"
    r"|romania|bulgaria|czech\w*|hungary|greece|ukraine|serbia|croatia|estonia|lithuania|latvia|israel|turkey"
    r"|brazil|mexico|argentina|colombia|chile|costa rica|japan|korea|philippines|vietnam|indonesia|malaysia"
    r"|thailand|taiwan|china|hong kong|south africa|nigeria|kenya|egypt|pakistan|dach|nordics|benelux)\b",
    re.I,
)
_INDIA_INCLUDED = re.compile(
    r"\b(?:world-?wide|global(?:ly)?|anywhere|everywhere|apac|asia(?:[- ]pacific)?|india)\b", re.I
)
# The posting itself opens the role to India; "offices in the US and India" does not.
_JD_ACCEPTS_INDIA = re.compile(
    r"\b(?:work|working|hire|hiring|remote|remotely|based|located|reside|live|candidates|applicants)"
    r"(?: (?!not\b)\w+){0,2} (?:from|in) (?:anywhere\b(?! in (?:the )?(?:us|u\.s|united|uk|eu|canada))|india\b)"
    r"|\b(?:remote|hire|hiring)[ ,(-]{1,3}(?:world-?wide|globally|anywhere\b(?! in (?:the )?(?:us|u\.s|united|uk|eu|canada)))",
    re.I,
)
_JD_FOREIGN_ONLY = re.compile(
    rf"\b(?:must|need to|required to|have to) (?:currently )?(?:be (?:physically )?(?:based|located|residing)|reside|live)"
    rf" (?:with)?in {_FOREIGN}\b|\b(?:us|u\.s\.|usa|uk|eu|canada)[- ]only\b|\bremote \(?within {_FOREIGN}\b",
    re.I,
)
_VISA_OFFERED = re.compile(r"sponsor", re.I)


def remote_country_limit(jd: str, meta: dict[str, Any] | None) -> str | None:
    """Where a remote job is limited to when that leaves out India, else None.

    "Remote - US" means hired in the US, not from anywhere. Lifted when the location or the
    posting also takes India (or the whole world), or when visa sponsorship is offered.
    Relocation help alone does not lift it: for a remote job that is a move within the country.
    """
    from .salary import is_remote_job, job_country, names_india

    meta = meta or {}
    location = str(meta.get("location") or "")
    if not is_remote_job(location, meta.get("remote")):
        return None
    if names_india(location) or _INDIA_INCLUDED.search(location):
        return None
    text = jd or ""
    limited = job_country(location) or _FOREIGN_REGION.search(location)
    if not limited and not _JD_FOREIGN_ONLY.search(text):
        return None
    if _JD_ACCEPTS_INDIA.search(text):
        return None
    if sponsorship_signal(text) == "offered" and any(
        _VISA_OFFERED.search(m.group(0)) for m in _OFFERS_SPONSORSHIP.finditer(text)
    ):
        return None
    return location if limited else "a country named in the JD"


def _needs_visa(meta: dict[str, Any] | None) -> bool:
    """True only for an onsite job in a known country other than India. Remote, Indian and
    unknown locations need no visa (or cannot be told apart), so a "no sponsorship" line is moot."""
    from .salary import is_remote_job, job_country

    meta = meta or {}
    location = str(meta.get("location") or "")
    if not location or is_remote_job(location, meta.get("remote")):
        return False
    country = job_country(location)
    return bool(country) and country != "IN"


def jd_skip_reason(
    config: AppConfig,
    title: str,
    jd: str,
    *,
    approved: bool = False,
    meta: dict[str, Any] | None = None,
) -> str | None:
    """Why this job should be skipped for low JD match, or None to go ahead.

    Fails open: a missing JD, resume or model never blocks an apply. A job the user
    ``approved`` in review is never second-guessed. A JD that rules out visa sponsorship is
    skipped when the job (``meta`` location/remote) is onsite outside India (sure rejection from
    India), and so is a remote job limited to other countries
    (``remote_country_limit``); one that offers sponsorship or relocation gets ``SPONSOR_BONUS`` added before the
    cutoff. ``min_jd_score <= 0`` turns all of this off.
    """
    if approved:
        return None
    minimum = config.application.min_jd_score
    if minimum <= 0:
        return None
    signal = sponsorship_signal(jd)
    if signal == "none" and _needs_visa(meta):
        logger.info("JD rules out visa sponsorship - skipping %r", title)
        return "JD rules out visa sponsorship"
    limit = remote_country_limit(jd, meta)
    if limit:
        return f"remote only within {limit[:80]}"
    try:
        score = resume_jd_score(config, jd)
    except Exception as exc:
        logger.warning("JD match unavailable (%s) - not filtering %r", exc, title)
        return None
    if score is None:
        logger.info("JD match: no score for %r (JD not readable) - not filtering", title)
        return None
    if signal == "offered":
        score += SPONSOR_BONUS
    lift = title_bonus(config, title)
    score += lift
    logger.info(
        "JD match %.2f (min %.2f)%s%s: %s",
        score,
        minimum,
        " +sponsor" if signal == "offered" else "",
        " +title" if lift else "",
        title,
    )
    if score < minimum:
        return f"JD match {score:.2f} below {minimum:.2f}"
    return None
