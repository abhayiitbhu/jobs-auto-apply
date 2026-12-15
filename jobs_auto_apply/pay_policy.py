"""What to answer to salary questions, from the job's posted pay and where the job is.

Three cases:
- Indian job (rupee pay, or located in India): lakhs. A posted range is answered at its
  midpoint, never below ``application.min_inr_salary_lpa`` and never above the range's top.
- Remote work for a foreign company: the posted range's midpoint (never below the remote
  floor), else ``compensation.remote_foreign``'s expected band.
- Onsite abroad: the posted range's midpoint (never below the country floor), else the
  country's median software engineer pay, scaled by how ``compensation.expected_ctc_lpa``
  compares with India's median. Never above the pay that buys the same lifestyle there, never
  below the country floor.

The answer is given in the currency the question names, when it names one.
"""

from __future__ import annotations

import re
from typing import Any

from .salary import (
    COUNTRY_CURRENCY,
    HOURS_PER_YEAR,
    SalaryRange,
    _looks_like_salary,
    combined_salary_text,
    convert,
    expected_pay_abroad,
    floors_from_config,
    foreign_floor,
    is_remote_job,
    job_country,
    parse_salary_ranges,
)

_CURRENT = re.compile(r"\b(current|present|last drawn)\b", re.I)
# Parts of pay we hold no figure for: never answered with the expected salary.
_OTHER_PAY = re.compile(r"\bother\b.{0,20}\b(component|compensation|benefit)|\bdeferred\b|claw\s?-?back", re.I)
_EXPECTED = re.compile(r"expect|desired|requirement|looking for|target", re.I)
_FIXED = re.compile(r"\bfixed\b", re.I)
# "Fixed + Variable", "total fixed and variable", "gross": the whole CTC, not the fixed part.
_NOT_FIXED_ONLY = re.compile(r"\bvariable\b|\btotal\b|\bgross\b|\+", re.I)


def asks_fixed_only(label: str) -> bool:
    return bool(_FIXED.search(label)) and not _NOT_FIXED_ONLY.search(label)


# A rupee figure that names a perk ("health insurance cover of ₹5L", "₹2L joining bonus").
_PERK_BEFORE = re.compile(
    r"\b(?:insurance|mediclaim|cover(?:age)?|bonus|stipend|allowance|reimburse\w*|budget|referral|esops?)\b"
    r"(?:(?!\b(?:ctc|salary|compensation|package|pay)\b)[^.\n;|]){0,25}$",
    re.I,
)
_PERK_AFTER = re.compile(
    r"\s*(?:(?:health|medical|life|term|group|joining|signing|referral|retention|performance|annual)\s+){0,2}"
    r"(?:insurance|mediclaim|cover(?:age)?|bonus|stipend|allowance|budget)\b",
    re.I,
)


def _is_perk(r: SalaryRange, text: str) -> bool:
    at = text.find(r.raw)
    if at < 0:
        return False
    return bool(_PERK_BEFORE.search(text[max(0, at - 50) : at]) or _PERK_AFTER.match(text, at + len(r.raw)))


_HOURLY = re.compile(r"hourly|per hour|/\s*h(?:ou)?r\b", re.I)
_LABEL_CODE = re.compile(r"\b(USD|EUR|GBP|CAD|SGD|AUD|AED|JPY|INR)\b")
_LABEL_SYMBOL = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY"}


def _fmt_lpa(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _job_ranges(job: Any) -> tuple[list[SalaryRange], list[SalaryRange]]:
    """(rupee ranges, foreign ranges) of the job's own posted pay."""
    meta = dict(getattr(job, "meta", None) or {})
    text = combined_salary_text(jd=getattr(job, "description", "") or "", meta=meta)
    ranges = parse_salary_ranges(text)
    inr = [r for r in ranges if r.currency == "INR" and not _is_perk(r, text)]
    foreign = [r for r in ranges if r.currency != "INR"]
    if foreign:
        inr = [r for r in inr if _looks_like_salary(r)]
    return inr, foreign


def _midpoint(r: SalaryRange, floor: float) -> float:
    """Middle of the range, raised to the floor, never above the range's top."""
    return min(max((r.min_value + r.max_value) / 2, floor), r.max_value)


def expected_lpa_for_job(config: Any, job: Any) -> float | None:
    """Expected CTC in lakhs for a job that posts a rupee range; None when it posts none."""
    inr, _ = _job_ranges(job)
    if not inr:
        return None
    return round(_midpoint(max(inr, key=lambda r: r.max_value), config.application.min_inr_salary_lpa), 1)


def indian_ctc_answer(config: Any, job: Any, label: str) -> str | None:
    """Job-specific answer to an Indian CTC question, or None to use the usual answer pipeline.

    "Current fixed CTC" is the fixed pay; "expected CTC" on a job with a posted range is
    the range's midpoint.
    """
    from .answers.compensation import ctc_want_kind, looks_like_compensation_question

    if not looks_like_compensation_question(label):
        return None
    want = ctc_want_kind(label)
    comp = config.compensation
    if want == "current" and asks_fixed_only(label) and comp.current_fixed_lpa:
        return _fmt_lpa(comp.current_fixed_lpa)
    if want == "expected":
        lpa = expected_lpa_for_job(config, job)
        if lpa is not None:
            return _fmt_lpa(lpa)
    return None


def _label_currency(label: str) -> str:
    m = _LABEL_CODE.search(label)
    if m:
        return m.group(1)
    for symbol, code in _LABEL_SYMBOL.items():
        if symbol in label:
            return code
    return ""


def _format(value: float, currency: str, period: str, *, want: str, numeric: bool, fx: dict[str, float]) -> str:
    """One yearly amount as the form wants it: in the asked currency, hourly when the job pays hourly."""
    step = 100
    if want and want != currency:
        converted = convert(value, currency, want, fx)
        if converted is not None:
            value, currency, step = converted, want, 1000
    if period == "hour":
        amount = round(value / HOURS_PER_YEAR)
        unit = "per hour"
    else:
        amount = int(round(value / step) * step)
        unit = "per year"
    if numeric:
        return str(amount)
    return f"{currency} {amount:,} {unit}, negotiable"


def _format_band(lo: float, hi: float, currency: str, *, want: str, numeric: bool, fx: dict[str, float]) -> str:
    if numeric:
        return _format(lo, currency, "year", want=want, numeric=True, fx=fx)
    parts = [_format(v, currency, "year", want=want, numeric=True, fx=fx) for v in (lo, hi)]
    cur = want if want and convert(1, currency, want, fx) is not None else currency
    return f"{cur} {int(parts[0]):,}–{int(parts[1]):,} per year, negotiable"


def _first_amount(text: str) -> str:
    """The first figure in a written salary as plain digits: "USD 70k per year" -> "70000"."""
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*([kK]\b)?", text)
    if not m:
        return ""
    value = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def _current_pay_in_india(config: Any, job: Any, label: str, *, numeric: bool) -> str | None:
    """Current pay in lakhs for a job in India; None for any other job, currency or an unset figure."""
    meta = dict(getattr(job, "meta", None) or {})
    _, foreign = _job_ranges(job)
    if foreign or job_country(str(meta.get("location") or "")) != "IN" or _label_currency(label) not in ("", "INR"):
        return None
    comp = config.compensation
    lpa = comp.current_fixed_lpa if asks_fixed_only(label) else comp.current_ctc_lpa
    if not lpa:
        return None
    if re.search(r"\bnumeric\b", label, re.I):  # a bare amount next to a currency picker
        return str(round(lpa * 100_000))
    return _fmt_lpa(lpa) if numeric else f"{_fmt_lpa(lpa)} LPA"


def ats_salary_answer(config: Any, job: Any, label: str, field: dict[str, Any] | None = None) -> str | None:
    """Answer to a salary question on a company's own application form, or None to leave it
    for you (current pay is told for jobs in India only, never to a foreign employer)."""
    if _OTHER_PAY.search(label):
        return None
    numeric = bool((field or {}).get("numeric")) or (field or {}).get("type") == "number"
    if _CURRENT.search(label):
        current = _current_pay_in_india(config, job, label, numeric=numeric)
        if not _EXPECTED.search(label):
            return current
        if current and not numeric:  # "Current and expected CTC"
            lpa = expected_lpa_for_job(config, job) or config.compensation.expected_ctc_lpa
            if lpa:
                return f"Current {current}, expected {_fmt_lpa(lpa)} LPA"
    fixed = str(getattr(getattr(config, "ats", None), "expected_salary", "") or "")
    if fixed:
        return (_first_amount(fixed) or None) if numeric else fixed
    meta = dict(getattr(job, "meta", None) or {})
    location = str(meta.get("location") or "")
    remote = meta.get("remote")
    comp = config.compensation
    inr, foreign = _job_ranges(job)

    if inr or (not foreign and job_country(location) == "IN"):
        lpa = expected_lpa_for_job(config, job) or comp.expected_ctc_lpa
        if not lpa:  # compensation.expected_ctc_lpa not set: left for you, never "0 LPA"
            return None
        return _fmt_lpa(lpa) if numeric else f"{_fmt_lpa(lpa)} LPA, negotiable"

    floors = floors_from_config(config)
    fx = floors.fx()
    want = _label_currency(label)
    if foreign:
        r = foreign[0]
        floor_cur, floor_amt, _ = foreign_floor(location, remote, floors)
        floor = convert(floor_amt, floor_cur, r.currency, fx) or 0
        return _format(_midpoint(r, floor), r.currency, r.period, want=want, numeric=numeric, fx=fx)

    period = "hour" if _HOURLY.search(label) else "year"
    country = "" if is_remote_job(location, remote) else job_country(location)
    abroad = floors.abroad_floors()
    asked = expected_pay_abroad(comp.expected_ctc_lpa, country, comp.market_pay, comp.ppp) or 0
    expected = max(round(asked, -3), abroad.get(country, 0))
    if expected:
        return _format(expected, COUNTRY_CURRENCY[country], period, want=want, numeric=numeric, fx=fx)
    rf = comp.remote_foreign
    if period == "hour":
        return _format(rf.hourly_expected * HOURS_PER_YEAR, rf.currency, "hour", want=want, numeric=numeric, fx=fx)
    return _format_band(rf.expected_min, rf.expected_max, rf.currency, want=want, numeric=numeric, fx=fx)
