"""Guardrails for factual answers (experience, skills, location) and the answer log.

Facts come from application_facts.yaml or from something the user typed. Anything
else is asked, never guessed.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import AppConfig
from ..profile.application_facts import load_application_facts
from ..question_keys import question_key

logger = logging.getLogger("job_apply")

HUMAN_SOURCES = frozenset({"manual", "interactive", "confirmed"})
# "claude": answered by Claude Code from the profile, with the source line noted.
TRUSTED_SOURCES = HUMAN_SOURCES | {"claude"}
RULE_SOURCES = frozenset({"config", "RAG"})

# Other wordings of a skill_years key. An alias only counts when its key is listed.
_ALIASES = {
    "spring": ("spring boot", "springboot"),
    "javascript": ("node js", "nodejs", "typescript"),
    "python": ("fastapi", "fast api", "django", "flask"),
    "ai_ml": (
        "ai ml",
        "ai",
        "ml",
        "llm",
        "llms",
        "rag",
        "agentic ai",
        "ai agents",
        "machine learning",
        "artificial intelligence",
        "large language models?",
    ),
    "genai": ("gen ai", "generative ai"),
    "java": ("microservices",),
    "fullstack": ("full stack",),
    "rest_apis": ("rest api", "restful apis?", "rest"),
    "kubernetes": ("k8s",),
    "ci_cd": ("ci cd", "cicd"),
    "azure": ("microsoft azure",),
    "langgraph": ("lang graph",),
    "react": ("react js", "reactjs", "react\\.js"),
    "kafka": ("messaging queue kafka", "messaging queue"),
    "prompt_engineering": ("prompt",),
    "claude_api": ("claude api", "anthropic api", "anthropic claude"),
    "aws_bedrock": ("bedrock",),
    "mcp": ("model context protocol", "model context protocol mcp"),
    "classical_ml": ("classical ml", "classical machine learning"),
    "bfsi": ("fintech", "banking financial services", "financial services"),
    "ai_foundry": ("microsoft foundry", "ms ai foundry", "azure ai foundry"),
    "nextjs": ("next js", "next\\.js"),
    "golang": ("go",),
    "cpp": ("c\\+\\+",),
    "insurance_claims": ("claims",),
    "architecture": ("software architecture", "system architecture", "technical architecture", "solution architecture"),
}
# Words that describe the kind of experience, not a different skill.
_FILLER = frozenset(
    {
        "a",
        "an",
        "and",
        "or",
        "the",
        "of",
        "in",
        "on",
        "with",
        "as",
        "using",
        "your",
        "you",
        "do",
        "have",
        "any",
        "total",
        "overall",
        "relevant",
        "professional",
        "work",
        "working",
        "hands",
        "hand",
        "experience",
        "years",
        "year",
        "yrs",
        "development",
        "developer",
        "developing",
        "programming",
        "engineer",
        "engineering",
        "lead",
        "senior",
        "backend",
        "frontend",
        "framework",
        "frameworks",
        "language",
        "technologies",
        "technology",
        "it",
        "software",
        "industry",
        "platform",
        "application",
        "applications",
        "building",
        "coding",
        "projects",
        "tools",
        "commercial",
        "area",
        "job",
        "description",
        "listed",
    }
)
_TOPIC = (
    re.compile(r"\bexp(?:erience)?\b(?:\s+do you have)?\s+(?:in|with|on|as|of)\s+(.+)"),
    re.compile(r"\byears? of\s+(.+?)\s+experience\b"),
)
_FACT = re.compile(
    r"how many years|\bexperience\b|hands[\s-]?on|proficien|worked (?:with|on)\b|familiar with|"
    r"relocat|residing|currently (?:located|living|based|working|employed)|current location|which .{0,20}(?:locations?|city|cities)",
    re.I,
)


def is_fact_question(question: str) -> bool:
    return bool(_FACT.search(question or ""))


def _match_topic(question: str, app_facts: dict[str, Any]) -> tuple[str, list[str], list[str]] | None:
    """(topic, matched skill_years keys, leftover words) for an experience question."""
    text = re.sub(r"\(.*?\)|\?.*$", " ", (question or "").lower())
    topic = next((m[1] for p in _TOPIC if (m := p.search(text))), "")
    if not topic:
        return None
    rest = " " + re.sub(r"[^a-z0-9+#]+", " ", topic) + " "
    keys = [str(k).lower() for k in (app_facts.get("skill_years") or {})]
    phrases = [(k.replace("_", " "), k) for k in keys] + [(a, k) for k in keys for a in _ALIASES.get(k, ())]
    matched: list[str] = []
    for phrase, key in sorted(phrases, key=lambda pair: len(pair[0]), reverse=True):
        rest, n = re.subn(rf"(?<![a-z0-9+#])(?:{phrase})(?![a-z0-9+#])", " ", rest)
        if n and key not in matched:
            matched.append(key)
    left = [w for w in rest.split() if w not in _FILLER and not re.fullmatch(r"\d+\+?|\+", w)]
    return topic, matched, left


def unlisted_topic(question: str, app_facts: dict[str, Any]) -> bool:
    """True when an experience question names something skill_years does not list."""
    found = _match_topic(question, app_facts)
    return bool(found and found[2])


def topic_years(question: str, app_facts: dict[str, Any]) -> float | None:
    """Years for an experience question whose topic is fully covered by skill_years.

    Several skills: the same value, or the largest for "X/Y" and "X or Y" (having
    one is enough); otherwise None, so the question is asked.
    """
    found = _match_topic(question, app_facts)
    if not found or found[2] or not found[1]:
        return None
    topic, keys, _ = found
    years: list[float] = []
    for key in keys:
        try:
            years.append(float(app_facts["skill_years"][key]))
        except (KeyError, TypeError, ValueError):
            return None
    if len(set(years)) == 1 or re.search(r"/|\bor\b", topic):
        return max(years)
    return None


def question_is_unlisted(config: AppConfig | Path, question: str) -> bool:
    return unlisted_topic(question, load_application_facts(config))


def _exact_key(store: dict[str, Any], question: str) -> str | None:
    """The store key holding the answer to this very question, if any.

    Entries are saved under ``memory_key``: "unique:<hash>" for a one-off question. A grouped key
    ("skill:ai_ml") is shared by many wordings, so it counts only while its last answer was given
    for this wording; a person's answer is also kept under the wording's own hash (``save_answer``).
    """
    from .labels import normalize_question_label
    from .memory_store import memory_key

    own = question_key(normalize_question_label(question))
    for key in (own, memory_key(question)):
        entry = store.get(key)
        if not isinstance(entry, dict):
            continue
        if key == own or key.startswith("unique:"):
            return key
        if question_key(normalize_question_label(str(entry.get("question") or ""))) == own:
            return key
    return None


def saved_source(store: dict[str, Any], question: str, answer: str) -> str:
    """Source of the saved entry behind ``answer``; "" when unknown."""
    key = _exact_key(store, question)
    exact = store.get(key) if key else None
    if isinstance(exact, dict):
        return str(exact.get("source") or "")
    sources = [str(e.get("source") or "") for e in store.values() if str(e.get("answer", "")) == answer]
    return next((s for s in sources if s in TRUSTED_SOURCES), sources[0] if sources else "")


def saved_answer_allowed(config: AppConfig | Path, store: dict[str, Any], question: str, source: str) -> bool:
    if not is_fact_question(question):
        return True
    if question_is_unlisted(config, question):
        # Only what the user typed for this exact question, never a look-alike.
        return source in TRUSTED_SOURCES and _exact_key(store, question) is not None
    return source in TRUSTED_SOURCES or source == "config"


def usable_saved_answer(
    config: AppConfig | Path, store: dict[str, Any], question: str, saved: str | None
) -> tuple[str | None, str]:
    """(answer, source) the fill step may use for ``question``; answer is None when not trusted.

    For an unlisted fact question the answer comes from this wording's own entry: the group entry
    ``saved`` was read from may hold a look-alike's answer.
    """
    if not saved:
        return None, ""
    source = saved_source(store, question, saved)
    if not saved_answer_allowed(config, store, question, source):
        return None, source
    if is_fact_question(question) and question_is_unlisted(config, question):
        entry = store.get(_exact_key(store, question) or "")
        saved = str(entry.get("answer") or "").strip() if isinstance(entry, dict) else ""
    return saved or None, source


_current_job: ContextVar[tuple[Path, dict[str, str]] | None] = ContextVar("answer_log_job", default=None)
_log_lock = threading.Lock()


def set_log_job(base_dir: Path, job: Any) -> None:
    meta = {name: str(getattr(job, name, "") or "") for name in ("source", "company", "title", "url")}
    meta["platform"] = meta.pop("source")
    _current_job.set((base_dir, meta))


def log_answer(question: str, answer: str, source: str) -> None:
    """Append one line to data/answer_log.jsonl for the job set by ``set_log_job``."""
    current = _current_job.get()
    if current is None:
        return
    base_dir, meta = current
    row = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **meta,
        "question": question,
        "answer": answer,
        "source": source,
    }
    try:
        path = base_dir / "data" / "answer_log.jsonl"
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("Could not write answer log: %s", exc)
