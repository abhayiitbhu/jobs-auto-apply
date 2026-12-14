"""Interview-date questions: pick the nearest date that is still ahead.

Recruiters ask "Availability for the interview (11 & 14 Dec)?" or offer radio
options like "18-Dec-26" / "19-Dec-26". The answer is always the earliest
offered date that is today or later. Yes/No questions are left to saved answers.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for m in names
}
_MONTH_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_YEAR = r"(?:[\s\-/,']+(\d{4}|\d{2})(?!\d))?"
# "11 & 14 Dec", "18-Dec-26", "27th June 2026"
_DAYS_THEN_MONTH = re.compile(
    rf"\b({_DAY}(?:\s*(?:,|&|and|or|/)\s*{_DAY})*)[\s\-]*(?:of\s+)?{_MONTH_RE}{_YEAR}",
    re.I,
)
# "Dec 18", "December 18th, 2026"
_MONTH_THEN_DAY = re.compile(rf"\b{_MONTH_RE}[\s\-]*({_DAY})(?!\d){_YEAR}", re.I)
_INTERVIEW = re.compile(
    r"interview|\bf2f\b|face[\s-]?to[\s-]?face|walk[\s-]?in|in[\s-]?person|hiring drive|\bdrive\b|"
    r"technical (?:round|discussion)",
    re.I,
)
_MONTH_SHORT = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _year(raw: str | None, month: int, day: int, today: date) -> int:
    if raw:
        y = int(raw)
        return y + 2000 if y < 100 else y
    # No year: this year, unless that is long past (a January date asked in December).
    try:
        guess = date(today.year, month, day)
    except ValueError:
        return today.year
    return today.year + 1 if guess < today - timedelta(days=60) else today.year


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_dates(text: str, today: date) -> list[date]:
    """Every day-month date in ``text``, in order of appearance."""
    found: list[tuple[int, date]] = []
    for match in _DAYS_THEN_MONTH.finditer(text):
        month = _MONTHS[_month_key(match.group(2))]
        for day_raw in re.findall(r"\d{1,2}", match.group(1)):
            day = int(day_raw)
            d = _safe_date(_year(match.group(3), month, day, today), month, day)
            if d:
                found.append((match.start(), d))
    if not found:
        for match in _MONTH_THEN_DAY.finditer(text):
            month = _MONTHS[_month_key(match.group(1))]
            day = int(re.match(r"\d+", match.group(2)).group(0))
            d = _safe_date(_year(match.group(3), month, day, today), month, day)
            if d:
                found.append((match.start(), d))
    return [d for _, d in sorted(found, key=lambda t: t[0])]


def _month_key(raw: str) -> str:
    key = raw.lower().rstrip(".")
    if key in _MONTHS:
        return key
    return key[:3]


def nearest_interview_date_answer(
    label: str,
    field: dict[str, Any],
    today: date | None = None,
) -> str | None:
    """The nearest offered interview date still ahead, shaped for ``field``; else ``None``."""
    if not _INTERVIEW.search(label or ""):
        return None
    today = today or date.today()
    options = [str(o).strip() for o in (field.get("options") or []) if str(o).strip()]
    if options:
        dated: list[tuple[date, str]] = []
        for opt in options:
            dates = parse_dates(opt, today)
            if len(dates) == 1:
                dated.append((dates[0], opt))
        future = sorted((d, o) for d, o in dated if d >= today)
        return future[0][1] if future else None
    if str(field.get("kind", "text")) not in ("text", "textarea", ""):
        return None
    future_dates = sorted(d for d in parse_dates(label, today) if d >= today)
    if not future_dates:
        return None
    d = future_dates[0]
    return f"Available on {d.day} {_MONTH_SHORT[d.month - 1]} {d.year}"
