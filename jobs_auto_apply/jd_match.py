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

from .config import AppConfig
from .embeddings import get_embeddings

logger = logging.getLogger("job_apply")

EmbedFn = Callable[[list[str]], list[list[float]]]

_CHUNK_WORDS = 100
_MIN_JD_WORDS = 40  # shorter than this is a failed scrape, not a job description
_FULL_SKILL_HITS = 4  # naming this many of the candidate's skills earns the full skill half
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


def score_jd(jd: str, resume: str, embed: EmbedFn, skills: list[str] | None = None) -> float | None:
    """How well a JD fits (roughly 0-1), or None when it cannot be judged.

    With ``skills``, half the score is embedding similarity and half is how many of those
    skills the JD names: similarity alone ranks a sales ad close to a real engineering one.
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
    overlap = min(len(skills_in(jd, skills)), _FULL_SKILL_HITS) / _FULL_SKILL_HITS
    return (similarity + overlap) / 2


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
    return score_jd(jd, resume, model.embed_documents, config.profile.core_skills)


def jd_skip_reason(config: AppConfig, title: str, jd: str, *, approved: bool = False) -> str | None:
    """Why this job should be skipped for low JD match, or None to go ahead.

    Fails open: a missing JD, resume or model never blocks an apply. A job the user
    ``approved`` in review is never second-guessed.
    """
    minimum = config.application.min_jd_score
    if approved or minimum <= 0:
        return None
    try:
        score = resume_jd_score(config, jd)
    except Exception as exc:
        logger.warning("JD match unavailable (%s) - not filtering %r", exc, title)
        return None
    if score is None:
        logger.info("JD match: no score for %r (JD not readable) - not filtering", title)
        return None
    logger.info("JD match %.2f (min %.2f): %s", score, minimum, title)
    if score < minimum:
        return f"JD match {score:.2f} below {minimum:.2f}"
    return None
