"""Check a drafted email's skill and years claims against the facts, without a model.

A skill with 0 in ``skill_years`` or a tool the profile never mentions must not appear; a number
of years may not exceed ``skill_years`` for the skills it is said about, or total experience.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from .answers.guard import _ALIASES
from .config import AppConfig
from .llm_answers import _TECH_VOCAB, _build_application_context
from .profile.application_facts import load_application_facts

# Aliases that are ordinary English; "go" is matched by its own case-sensitive pattern.
_PLAIN_WORDS = frozenset({"go", "claims"})
# "Go" the language, not "happy to go" or "Go ahead".
_GO = r"(?-i:(?<![\w+#.-])Go(?![\w+#-])(?!\s+(?:ahead|through|over)\b))"
_NUMBERS = [
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
]
_YEARS = re.compile(rf"\b(?P<n>\d+(?:\.\d+)?|{'|'.join(_NUMBERS)})\s*\+?\s*(?:years?|yrs?)\b(?!\s+(?:ago|old))", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_WITH = re.compile(r"\b(?:in|with|using|on)\b", re.I)
_CLAUSE_END = re.compile(r"[,;:]|\b(?:including|where|while|and i)\b", re.I)


def _pattern(phrases: list[str]) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w+#])(?:{'|'.join(phrases)})(?![\w+#])", re.I)


def _skills(app_facts: dict[str, Any]) -> dict[str, tuple[float, re.Pattern[str]]]:
    out: dict[str, tuple[float, re.Pattern[str]]] = {}
    for key, value in (app_facts.get("skill_years") or {}).items():
        name = str(key).lower()
        if len(name) < 2 or not isinstance(value, int | float):  # "r" matches too much
            continue
        phrases = [r"[\s-]+".join(map(re.escape, name.split("_")))]
        phrases += [a for a in _ALIASES.get(name, ()) if a not in _PLAIN_WORDS]
        if name == "golang":
            phrases.append(_GO)
        out[name] = (float(value), _pattern(phrases))
    return out


def _total_years(config: AppConfig) -> float:
    path = config.base_dir / "profile" / "resume_facts.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    return float((raw or {}).get("total_experience_years") or config.profile.years_experience)


def bad_claims(config: AppConfig, text: str, *, ignore: tuple[str, ...] = (), source: str = "") -> list[str]:
    """One line per unsupported claim, worded for the rewrite request; empty when the draft is true.

    ``ignore`` holds the company and role names: naming them is not a claim. ``source`` is the post
    being answered: a tool it names may be echoed back, but never claimed as a skill with 0 years.
    """
    skills = _skills(load_application_facts(config))
    for name in sorted(filter(None, (n.strip() for n in ignore)), key=len, reverse=True):
        if len(name) < 3:  # "Go", "AI", "R" would blank real claims
            continue
        text = re.sub(rf"(?<![\w+#]){re.escape(name)}(?![\w+#])", " ", text, flags=re.I)
    problems: list[str] = []

    for years, pattern in skills.values():
        if years == 0 and (found := pattern.search(text)):
            problems.append(f"{found[0]}: 0 years, don't claim it")

    profile = _build_application_context(config).lower()
    for term in _TECH_VOCAB:
        if _pattern([re.escape(term)]).search(profile):
            continue
        if source and _pattern([_GO if term == "go" else re.escape(term)]).search(source):
            continue
        pattern = _pattern([_GO if term == "go" else re.escape(term)])
        found = pattern.search(text)
        if found and not any(p.startswith(f"{found[0]}:") for p in problems):
            problems.append(f"{found[0]}: not in your profile, don't claim it")

    total = _total_years(config)
    for sentence in _SENTENCE.split(text):
        for claim in _YEARS.finditer(sentence):
            raw = claim["n"].lower()
            number = float(_NUMBERS.index(raw) + 1) if raw in _NUMBERS else float(raw)
            # What the number is about: the words after it, else the words before it in the same clause.
            after = _CLAUSE_END.split(_YEARS.split(sentence[claim.end() :])[0])[0]
            before = _CLAUSE_END.split(sentence[: claim.start()])[-1]
            # "4.5 years of backend work in Python": the first part naming a skill is what is counted.
            said = []
            for part in _WITH.split(after):
                if said := [y for y, p in skills.values() if y and p.search(part)]:
                    break
            said = said or [y for y, p in skills.values() if y and p.search(before)]
            limit = min([total, *said])
            if number > limit:
                about = " ".join(f"{claim[0]} {after}".split()).strip(" .!?")
                problems.append(f'"{about}": the true figure is {limit:g} years, don\'t claim more')
    return list(dict.fromkeys(problems))
