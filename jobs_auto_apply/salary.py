from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass
class SalaryRange:
    """One pay figure. INR values are lakhs per year; other currencies are full units per year
    (an hourly or monthly figure is annualised, and ``period`` says how it was written)."""

    currency: str  # INR | USD | GBP | EUR | CAD | SGD | AUD | AED
    min_value: float
    max_value: float
    raw: str
    period: str = "year"  # year | month | hour

    @property
    def max_inr_lpa(self) -> float:
        if self.currency == "INR":
            return self.max_value
        return 0.0


HOURS_PER_YEAR = 2000
_PERIOD_MULTIPLIER = {"year": 1, "month": 12, "hour": HOURS_PER_YEAR}

# Rupees per unit, to compare pay across currencies. Rough rates are enough for a floor check.
DEFAULT_FX_TO_INR: dict[str, float] = {
    "USD": 85,
    "EUR": 92,
    "GBP": 108,
    "CAD": 62,
    "SGD": 64,
    "AUD": 56,
    "AED": 23,
    "JPY": 0.57,
    "INR": 1,
}
# Local currency that buys what 1 US dollar buys in the US: World Bank PPP for household
# spending (PA.NUS.PRVT.PP), 2025. Turns Indian pay into the pay for a similar lifestyle abroad.
DEFAULT_PPP: dict[str, float] = {
    "IN": 19.84,
    "US": 1,
    "GB": 0.702,
    "DE": 0.719,
    "NL": 0.767,
    "CA": 1.26,
    "SG": 1.024,
    "AE": 2.527,
    "JP": 103.3,
}
# Median yearly software engineer pay (total compensation, all levels) per country in its own
# currency: levels.fyi, December 2026.
DEFAULT_MARKET_PAY: dict[str, float] = {
    "IN": 3_049_084,
    "US": 200_000,
    "GB": 95_098,
    "DE": 87_036,
    "NL": 99_500,
    "CA": 142_735,
    "SG": 116_000,
    "AE": 338_000,
    "JP": 8_646_149,
}
# Lowest yearly pay worth relocating for, in the country's currency: about the work-visa minimum.
DEFAULT_ABROAD_FLOORS: dict[str, float] = {
    "US": 90_000,
    "GB": 41_700,
    "DE": 53_100,
    "NL": 74_000,
    "CA": 75_000,
    "SG": 100_000,
    "AE": 180_000,
}
COUNTRY_CURRENCY = {
    "US": "USD",
    "GB": "GBP",
    "DE": "EUR",
    "NL": "EUR",
    "CA": "CAD",
    "SG": "SGD",
    "AE": "AED",
    "JP": "JPY",
    "IN": "INR",
}


@dataclass
class ForeignFloors:
    """Lowest pay for jobs paid in another currency: remote work for a foreign company, or
    relocating abroad (per country)."""

    remote_currency: str = "USD"
    remote_floor: float = 40_000
    abroad: dict[str, float] | None = None
    fx_to_inr: dict[str, float] | None = None

    def fx(self) -> dict[str, float]:
        return {**DEFAULT_FX_TO_INR, **(self.fx_to_inr or {})}

    def abroad_floors(self) -> dict[str, float]:
        return DEFAULT_ABROAD_FLOORS if self.abroad is None else self.abroad


def convert(amount: float, src: str, dst: str, fx: dict[str, float]) -> float | None:
    if src == dst:
        return amount
    if src not in fx or dst not in fx:
        return None
    return amount * fx[src] / fx[dst]


def same_lifestyle_pay(lpa: float, country: str, ppp: dict[str, float]) -> float | None:
    """Yearly pay in the country's currency that buys there what ``lpa`` lakhs buy in India."""
    if not lpa or country not in COUNTRY_CURRENCY or not ppp.get("IN") or not ppp.get(country):
        return None
    return lpa * 100_000 / ppp["IN"] * ppp[country]


def expected_pay_abroad(lpa: float, country: str, market: dict[str, float], ppp: dict[str, float]) -> float | None:
    """Yearly pay to ask for in a country: as far above or below the software engineer median
    there as ``lpa`` lakhs is in India, but no more than the same-lifestyle pay."""
    # Both tables map India and the country to equivalent amounts, so the same scaling applies.
    amounts = [v for table in (market, ppp) if (v := same_lifestyle_pay(lpa, country, table)) is not None]
    return min(amounts) if amounts else None


# Location words → ISO country. Matched case-insensitively, except "US", which is also a word.
_COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "IN": (
        "india",
        "bengaluru",
        "bangalore",
        "delhi",
        "mumbai",
        "pune",
        "hyderabad",
        "chennai",
        "gurgaon",
        "gurugram",
        "noida",
        "kolkata",
        "ahmedabad",
    ),
    "US": (
        "united states",
        "usa",
        "u.s.",
        "san francisco",
        "new york",
        "nyc",
        "seattle",
        "austin",
        "boston",
        "los angeles",
        "chicago",
        "bay area",
        "palo alto",
        "mountain view",
        "denver",
        "miami",
    ),
    "GB": ("united kingdom", "uk", "u.k.", "london", "england", "manchester", "edinburgh", "scotland"),
    "DE": ("germany", "berlin", "munich", "hamburg", "frankfurt"),
    "NL": ("netherlands", "amsterdam", "rotterdam", "utrecht"),
    "CA": ("canada", "toronto", "vancouver", "montreal"),
    "SG": ("singapore",),
    "AE": ("united arab emirates", "uae", "dubai", "abu dhabi"),
    "JP": ("japan", "tokyo", "osaka", "kyoto", "yokohama", "fukuoka"),
}


def job_country(location: str) -> str:
    """The country a job's location names first, or "" when it names none."""
    text = location or ""
    low = text.lower()
    best: tuple[int, str] | None = None
    for code, aliases in _COUNTRY_ALIASES.items():
        for alias in aliases:
            m = re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", low)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), code)
    us = re.search(r"\bUS\b", text)
    if us and (best is None or us.start() < best[0]):
        best = (us.start(), "US")
    return best[1] if best else ""


def names_india(location: str) -> bool:
    """True when India or one of its cities is anywhere in the location, not just named first."""
    low = (location or "").lower()
    return any(re.search(rf"(?<![a-z]){re.escape(a)}(?![a-z])", low) for a in _COUNTRY_ALIASES["IN"])


def is_remote_job(location: str, remote: bool | None) -> bool:
    return bool(remote) or "remote" in (location or "").lower()


# ₹7.2L - ₹9.6L | ₹35L | ₹60,000 - ₹1L (monthly) | Rs 35 LPA
_L_SUFFIX = r"(?:L|LPA|lakhs?|lacs?)"
# Wellfound renders ranges with en/em dashes (e.g. "₹20L – ₹25L"), not just ASCII hyphen.
_DASH = r"[-\u2013\u2014]"
# "Rs" must start a word and a lakh suffix must end one: "years 2" or "customers 1 Lead"
# is not pay. Without this, text like "8 years 2 of which" parsed as ₹2L and blocked the job.
_RUPEE = r"(?:₹|(?<![A-Za-z])(?:Rs\.?|INR))"
_INR_RANGE = re.compile(
    rf"{_RUPEE}\s*([\d,]+(?:\.\d+)?)\s*({_L_SUFFIX}\b)?"
    rf"(?:\s*{_DASH}\s*{_RUPEE}?\s*([\d,]+(?:\.\d+)?)\s*({_L_SUFFIX}\b)?)?",
    re.I,
)
# 2.5L - 15L | 7.2L-9.6L (Wellfound sometimes omits ₹ on the range)
_INR_BARE = re.compile(
    rf"\b([\d.]+)\s*{_L_SUFFIX}\s*{_DASH}\s*([\d.]+)\s*{_L_SUFFIX}\b",
    re.I,
)
_INR_SINGLE = re.compile(
    rf"{_RUPEE}\s*([\d,]+(?:\.\d+)?)\s*{_L_SUFFIX}\b",
    re.I,
)
# 10-15 LPA | CTC: 10 - 15 Lakhs | 12 to 18 lacs p.a. (no rupee sign). "Lakh" alone also counts
# users or downloads, so a lakh/lac range needs a pay word before it or "per annum" after it.
_INR_WORDS = re.compile(
    r"(?:\b(ctc|salary|package|compensation|pay)\b[^\n\d]{0,20})?"
    rf"(?<![\d.,])(\d+(?:\.\d+)?)\s*(?:{_DASH}|to)\s*(\d+(?:\.\d+)?)\s*(lpa|lakhs?|lacs?)\b"
    r"(\s*(?:p\.?\s?a\b\.?|per\s+annum|per\s+year|/\s*(?:annum|yr|year)\b))?",
    re.I,
)
# 18 LPA (no rupee sign): "LPA" is never anything but pay.
_LPA_SINGLE = re.compile(r"(?<![\d.,])(\d+(?:\.\d+)?)\s*LPA\b", re.I)
# A monthly figure says so right after it ("₹60,000 - ₹1L per month", "₹50,000/month (monthly)")
# or just before it ("Monthly stipend: ₹50,000"). Elsewhere in a JD "per month" or "8 PM" says
# nothing about the pay.
_MONTHLY_AFTER = re.compile(
    r"\s*\(?\s*(?:/\s*(?:month|mo)\b|per\s+month\b|monthly\b|p\.?m\.?(?![a-z]))\)?",
    re.I,
)
_MONTHLY_BEFORE = re.compile(r"(?:\bmonthly\b|\bper\s+month\b|/\s*month\b)[^\n\d]{0,30}$", re.I)
# $150K – $200K | $150,000 - $180,000 per year | USD 120k | $35 - $50/hr | SGD 8,000 per month | $90k CAD
_CUR = r"US\$|USD|C\$|CAD|S\$|SGD|A\$|AUD|AED|GBP|EUR|\$|£|€"
_FX_AMT = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kK])?"
_FOREIGN = re.compile(
    rf"(?<![A-Za-z])({_CUR})\s*{_FX_AMT}"
    rf"(?:\s*(?:{_DASH}|to)\s*(?:{_CUR})?\s*{_FX_AMT})?"
    r"(\s*(?:USD|CAD|SGD|AUD|EUR|GBP|AED)\b)?"
    r"(?:\s*(?:/\s*|per\s+|an?\s+)(hour|hr|h|month|mo|year|yr|annum)\b|\s+(hourly|monthly|annually|yearly)\b)?",
    re.I,
)
# 150k-200k USD | 120,000 EUR per year: the currency only after the figures. Same groups as
# _FOREIGN, with an empty prefix.
_FOREIGN_SUFFIX = re.compile(
    rf"(?<![\w$€£.,])(){_FX_AMT}"
    rf"(?:\s*(?:{_DASH}|to)\s*{_FX_AMT})?"
    r"(\s*(?:USD|CAD|SGD|AUD|EUR|GBP|AED)\b)"
    r"(?:\s*(?:/\s*|per\s+|an?\s+)(hour|hr|h|month|mo|year|yr|annum)\b|\s+(hourly|monthly|annually|yearly)\b)?",
    re.I,
)
_CUR_CODE = {
    "US$": "USD",
    "USD": "USD",
    "$": "USD",
    "C$": "CAD",
    "CAD": "CAD",
    "S$": "SGD",
    "SGD": "SGD",
    "A$": "AUD",
    "AUD": "AUD",
    "AED": "AED",
    "GBP": "GBP",
    "£": "GBP",
    "EUR": "EUR",
    "€": "EUR",
}
_PERIOD_WORD = {
    "hour": "hour",
    "hr": "hour",
    "h": "hour",
    "hourly": "hour",
    "month": "month",
    "mo": "month",
    "monthly": "month",
}
_BIG_UNIT_AFTER = re.compile(r"\s*(?:m|mm|b|bn|million|billion)\b", re.I)
# A perk right after the figure ("$1,500 learning budget", "$500/month wellness stipend").
# Up to 3 words in between, none of them a pay word, so "$150k base salary plus bonus" stays pay.
_BENEFIT_AFTER = re.compile(
    r"[ \t]*(?:/[ \t]*(?:month|mo|year|yr)[ \t]*)?"
    r"(?:(?!(?:salary|base|pay|compensation|comp|ote|plus|and)\b)[a-z-]+[ \t]+){0,3}?"
    r"(?:stipends?|budgets?|allowances?|wellness|reimburse\w*|perks?|credits?|gifts?|"
    r"equipment|home[- ]office|learning|education|per diem|bonus(?:es)?|relocation|equity|"
    r"grants?|rsus?|stock|options|retention)\b",
    re.I,
)


# A company's revenue or what its product saves, not pay: "$30k MRR", "saves teams up to $20,000".
_REVENUE_AFTER = re.compile(r"\+?\s*(?:in\s+)?(?:mrr|arr|revenue|funding|gmv|raised)\b", re.I)
_REVENUE_BEFORE = re.compile(
    r"(?:\bsav(?:e|es|ed|ing)\b(?:\s+[a-z]+){0,4}|\b(?:raised|mrr|arr|revenue of|funding of))\s*(?:of\s+|:\s*)?$",
    re.I,
)


def _foreign_range(m: re.Match[str], text: str) -> SalaryRange | None:
    """One foreign-currency pay figure, annualised; None for funding sums and bare small numbers."""
    if _BIG_UNIT_AFTER.match(text, m.end()) or _REVENUE_AFTER.match(text, m.end()):
        return None
    if _REVENUE_BEFORE.search(text[max(0, m.start() - 60) : m.start()]):
        return None
    prefix, lo_s, lo_k, hi_s, hi_k, suffix, per, per_word = m.groups()
    currency = _CUR_CODE.get((prefix or "").upper(), "")
    if suffix and prefix in ("", "$"):
        currency = _CUR_CODE[suffix.strip().upper()]
    if not currency:
        return None
    lo = _parse_amount(lo_s)
    hi = _parse_amount(hi_s) if hi_s else lo
    if lo_k:
        lo *= 1000
    if hi_s and hi_k:
        hi *= 1000
    elif not hi_s and lo_k:
        hi = lo
    if hi_k and not lo_k and lo < 1000:
        lo *= 1000
    if lo_k and hi_s and not hi_k and hi < 1000:
        hi *= 1000
    if _BENEFIT_AFTER.match(text, m.end()):
        return None  # "$1,500 learning budget", "$500/month wellness": a perk, not pay
    explicit = per or per_word
    period = _PERIOD_WORD.get((explicit or "").lower(), "year")
    if not (lo_k or hi_k):
        # Without a "k" a small figure is a stray number or a perk, not a salary.
        if not explicit and hi < 10_000:
            return None
        if period == "month" and hi < 1_000:
            return None
    mult = _PERIOD_MULTIPLIER[period]
    return SalaryRange(
        currency=currency,
        min_value=min(lo, hi) * mult,
        max_value=max(lo, hi) * mult,
        raw=m.group(0).strip(),
        period=period,
    )


LOCATION_BLOCKED = re.compile(
    r"not accepting applications from your current location|"
    r"cannot apply from your (?:current )?location|"
    r"applications (?:are )?not (?:being )?accepted from",
    re.I,
)


def _parse_amount(s: str) -> float:
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return 0.0


def _has_lakh_suffix(suffix: str | None) -> bool:
    return bool(suffix and suffix.strip())


def _monthly_near(m: re.Match[str], text: str) -> bool:
    """True when the words right around a rupee figure say it is monthly."""
    if _MONTHLY_AFTER.match(text, m.end()):
        return True
    return bool(_MONTHLY_BEFORE.search(text[max(0, m.start() - 60) : m.start()]))


def _is_monthly_inr_range(
    lo_amt: float,
    lo_suffix: str | None,
    hi_amt: float,
    hi_suffix: str | None,
    *,
    said_monthly: bool,
) -> bool:
    if said_monthly:
        return True
    lo_has_l = _has_lakh_suffix(lo_suffix)
    hi_has_l = _has_lakh_suffix(hi_suffix)
    if lo_has_l and hi_has_l:
        return False
    # A rupee figure under one lakh is not a year's pay: "₹60,000 - ₹1L" is per month.
    if not lo_has_l and 1_000 <= lo_amt < 100_000:
        return True
    return bool(not hi_has_l and 1_000 <= hi_amt < 100_000)


def _inr_token_to_lpa(amount: float, suffix: str | None, *, monthly: bool) -> float:
    if _has_lakh_suffix(suffix):
        if monthly and amount < 10:
            # ₹1L in "₹60,000 - ₹1L" means ₹1 lakh/month → 12 LPA
            return amount * 12.0
        return amount
    lakhs = amount / 100_000.0
    return lakhs * 12.0 if monthly else lakhs


# A pay word just before a rupee figure: "CTC: ₹ 12 - ₹ 18", "Salary ₹ 20 - ₹ 30".
_PAY_BEFORE = re.compile(r"\b(?:ctc|salary|compensation|package|pay)\b[^\n\d₹]{0,15}$", re.I)


_INR_PERK_AFTER = re.compile(
    r"[ \t]*(?:/[ \t]*(?:month|mo|year|yr)[ \t]*)?(?:(?!(?:salary|base|pay|ctc|compensation|ote|plus|and)\b)[a-z-]+[ \t]+){0,3}?"
    r"(?:budgets?|allowances?|insurance|cover(?:age)?|wellness|reimburse\w*|perks?|credits?|gifts?|"
    r"equipment|home[- ]office|learning|education|per diem|bonus(?:es)?|relocation|equity|esops?|"
    r"grants?|rsus?|stock|options|retention|joining|referral)\b",
    re.I,
)
# A perk or company sum before the figure: "ESOP worth ₹2.5L", "health insurance of ₹5L", "raised ₹2.5L".
_INR_PERK_BEFORE = re.compile(
    r"(?:\b(?:esops?|insurance|cover(?:age)?|bonus|budget|allowance|equity|raised|funding|revenue|mrr|arr)\b"
    r"[^\n\d₹]{0,25})$",
    re.I,
)


def _inr_is_perk(m: re.Match[str], text: str) -> bool:
    """True when a rupee figure is a perk or company sum (insurance, ESOPs, budget), not the job's pay."""
    if _PAY_BEFORE.search(text[max(0, m.start() - 40) : m.start()]):
        return False
    if _INR_PERK_AFTER.match(text, m.end()) or _REVENUE_AFTER.match(text, m.end()):
        return True
    return bool(_INR_PERK_BEFORE.search(text[max(0, m.start() - 40) : m.start()]))


def _inr_range_from_match(m: re.Match[str], text: str) -> SalaryRange | None:
    if _inr_is_perk(m, text):
        return None
    lo_amt = _parse_amount(m.group(1))
    lo_suffix = m.group(2)
    hi_amt = _parse_amount(m.group(3)) if m.group(3) else lo_amt
    hi_suffix = m.group(4) if m.group(3) else lo_suffix
    if lo_amt <= 0:
        return None
    # "₹5 - 8 LPA": one suffix covers both small figures.
    if not _has_lakh_suffix(lo_suffix) and lo_amt < 1_000:
        lo_suffix = hi_suffix
    if not _has_lakh_suffix(hi_suffix) and hi_amt < 1_000:
        hi_suffix = lo_suffix
    if not _has_lakh_suffix(lo_suffix) and not _has_lakh_suffix(hi_suffix) and max(lo_amt, hi_amt) < 1_000:
        # "CTC: ₹ 12 - ₹ 18" means lakhs; a lone "₹1" or "₹500" is a placeholder or a perk.
        pay_word = _PAY_BEFORE.search(text[max(0, m.start() - 40) : m.start()])
        if not (m.group(3) and pay_word and 1 <= lo_amt <= hi_amt <= 200):
            return None
        return SalaryRange(currency="INR", min_value=lo_amt, max_value=hi_amt, raw=m.group(0).strip())

    monthly = _is_monthly_inr_range(lo_amt, lo_suffix, hi_amt, hi_suffix, said_monthly=_monthly_near(m, text))
    lo_lpa = _inr_token_to_lpa(lo_amt, lo_suffix, monthly=monthly)
    hi_lpa = _inr_token_to_lpa(hi_amt, hi_suffix, monthly=monthly)
    return SalaryRange(
        currency="INR",
        min_value=min(lo_lpa, hi_lpa),
        max_value=max(lo_lpa, hi_lpa),
        raw=text[m.start() : _end_with_period(m, text)],
    )


def _end_with_period(m: re.Match[str], text: str) -> int:
    """End of the match, including a following "per month" so the stored snippet keeps it."""
    period = _MONTHLY_AFTER.match(text, m.end())
    return period.end() if period else m.end()


def parse_salary_ranges(text: str) -> list[SalaryRange]:
    found: list[SalaryRange] = []
    seen_raw: set[str] = set()
    covered_spans: list[tuple[int, int]] = []

    def add_range(rng: SalaryRange | None) -> None:
        if rng is None or rng.raw in seen_raw or rng.max_value <= 0:
            return
        seen_raw.add(rng.raw)
        found.append(rng)

    def _num(s: str | None) -> float:
        return _parse_amount(s) if s else 0.0

    def add(currency: str, lo: float, hi: float, raw: str) -> None:
        if raw in seen_raw or (lo <= 0 and hi <= 0):
            return
        seen_raw.add(raw)
        found.append(SalaryRange(currency=currency, min_value=lo, max_value=hi, raw=raw))

    foreign_spans: list[tuple[int, int]] = []
    for m in _FOREIGN.finditer(text):
        foreign_spans.append(m.span())
        add_range(_foreign_range(m, text))
    for m in _FOREIGN_SUFFIX.finditer(text):
        if not any(start < m.end() and m.start() < end for start, end in foreign_spans):
            add_range(_foreign_range(m, text))

    for m in _INR_RANGE.finditer(text):
        covered_spans.append(m.span())
        add_range(_inr_range_from_match(m, text))

    for m in _INR_BARE.finditer(text):
        lo = _num(m.group(1))
        hi = _num(m.group(2))
        if lo > 0:
            add("INR", lo, hi, m.group(0))

    for m in _INR_BARE.finditer(text):
        covered_spans.append(m.span())

    def covered(m: re.Match[str]) -> bool:
        return any(start < m.end() and m.start() < end for start, end in covered_spans)

    for m in _INR_WORDS.finditer(text):
        lo, hi = _num(m.group(2)), _num(m.group(3))
        if covered(m) or not (m.group(4).lower() == "lpa" or m.group(1) or m.group(5)) or hi <= 0:
            continue
        covered_spans.append(m.span())
        add("INR", min(lo, hi), max(lo, hi), m.group(0).strip())

    for m in _INR_SINGLE.finditer(text):
        if covered(m) or _inr_is_perk(m, text):
            continue
        val = _num(m.group(1))
        raw = m.group(0)
        if val > 0 and raw not in seen_raw:
            covered_spans.append(m.span())
            add("INR", val, val, raw)

    for m in _LPA_SINGLE.finditer(text):
        val = _num(m.group(1))
        if not covered(m) and val > 0:
            add("INR", val, val, m.group(0))

    return found


def is_location_blocked(text: str) -> bool:
    return bool(LOCATION_BLOCKED.search(text))


def combined_salary_text(*, jd: str = "", meta: dict[str, Any] | None = None, modal: str = "") -> str:
    """Merge salary-bearing snippets (modal header, JD, stored meta).

    ``meta["listed_salary"]`` is the job's own pay as scraped, and is used alone: page and JD
    text also carry other jobs' pay, funding amounts and budgets. ``salary_display`` may have
    been derived from such text, so it is only a fallback.
    """
    meta = meta or {}
    own = str(meta.get("listed_salary") or "")
    if parse_salary_ranges(own):
        return own
    text = "\n".join(p for p in (modal, jd) if p)
    stored = str(meta.get("salary_display") or "")
    if stored and not parse_salary_ranges(text):
        text = "\n".join(p for p in (stored, text) if p)
    return text


def _looks_like_salary(r: SalaryRange) -> bool:
    """Tell a rupee pay figure from a stray amount (bonus, stipend) on a foreign-currency job."""
    return r.max_value >= 1 and (r.min_value != r.max_value or "lpa" in r.raw.lower())


def foreign_floor(location: str, remote: bool | None, floors: ForeignFloors) -> tuple[str, float, str]:
    """(currency, yearly floor, label) for a job paid in another currency.

    Onsite in a listed country: that country's floor. Remote, in India, or location unknown:
    the remote floor. (is_salary_eligible checks onsite India jobs against the INR threshold.)
    """
    country = "" if is_remote_job(location, remote) else job_country(location)
    abroad = floors.abroad_floors()
    if country and country != "IN" and country in abroad:
        return COUNTRY_CURRENCY[country], abroad[country], f"{country} floor"
    return floors.remote_currency, floors.remote_floor, "remote floor"


def _foreign_eligible(
    ranges: list[SalaryRange], *, location: str, remote: bool | None, floors: ForeignFloors
) -> tuple[bool, str]:
    cur, floor, label = foreign_floor(location, remote, floors)
    fx = floors.fx()
    best: float | None = None
    for r in ranges:
        value = convert(r.max_value, r.currency, cur, fx)
        if value is not None and (best is None or value > best):
            best = value
    if best is None:
        return True, f"non-INR salary ({ranges[0].raw})"
    if best >= floor:
        return True, f"{cur} {best:,.0f} >= {label} {floor:,.0f}"
    return False, f"{cur} {best:,.0f} < {label} {floor:,.0f}"


def is_salary_eligible(
    text: str,
    *,
    min_inr_lpa: float = 25.0,
    floors: ForeignFloors | None = None,
    location: str = "",
    remote: bool | None = None,
) -> tuple[bool, str]:
    """
    Apply only when:
    - no salary listed, OR
    - INR max >= min_inr_lpa, OR
    - foreign-currency max >= the floor for the job (remote or the country it is in)
    """
    ranges = parse_salary_ranges(text)
    if not ranges:
        return True, "no salary listed"

    inr = [r for r in ranges if r.currency == "INR"]
    non_inr = [r for r in ranges if r.currency != "INR"]
    if non_inr:
        inr = [r for r in inr if _looks_like_salary(r)]
        if not inr:
            floors = floors or ForeignFloors()
            if not is_remote_job(location, remote) and job_country(location) == "IN":
                # An India job that posts pay in dollars: same INR threshold as any India job.
                fx = floors.fx()
                lpa = [v / 100_000 for r in non_inr if (v := convert(r.max_value, r.currency, "INR", fx)) is not None]
                if lpa:
                    best = max(lpa)
                    if best >= min_inr_lpa:
                        return True, f"INR {best:.1f}L ({non_inr[0].raw}) >= {min_inr_lpa:g}L"
                    return False, f"INR {best:.1f}L ({non_inr[0].raw}) < {min_inr_lpa:g}L threshold"
            return _foreign_eligible(non_inr, location=location, remote=remote, floors=floors)

    max_inr = max(r.max_inr_lpa for r in inr)
    if max_inr >= min_inr_lpa:
        return True, f"INR {max_inr:g}L >= {min_inr_lpa:g}L"

    return False, f"INR {max_inr:g}L < {min_inr_lpa:g}L threshold"


def eligibility_summary(
    text: str,
    *,
    min_inr_lpa: float = 25.0,
    floors: ForeignFloors | None = None,
    location: str = "",
    remote: bool | None = None,
) -> dict[str, Any]:
    salary_ok, salary_reason = is_salary_eligible(
        text, min_inr_lpa=min_inr_lpa, floors=floors, location=location, remote=remote
    )
    loc_blocked = is_location_blocked(text)
    ranges = parse_salary_ranges(text)
    return {
        "salary_eligible": salary_ok,
        "salary_reason": salary_reason,
        "salary_display": ranges[0].raw if ranges else "",
        "location_blocked": loc_blocked,
        "eligible_to_apply": salary_ok and not loc_blocked,
        "block_reason": (
            "location not accepted for your profile" if loc_blocked else (salary_reason if not salary_ok else "")
        ),
    }


def extract_salary_from_text(text: str) -> str:
    """Pull the salary snippet from a Wellfound card or page header."""
    if not text:
        return ""
    ranges = parse_salary_ranges(text)
    if ranges:
        return ranges[0].raw
    for line in text.split("\n"):
        line = line.strip()
        if not line or len(line) > 120:
            continue
        if "₹" in line or re.search(r"\b\d+(?:\.\d+)?\s*L\b", line, re.I):
            return line
    return ""


def job_where(meta: dict[str, Any] | None) -> dict[str, Any]:
    meta = meta or {}
    remote = meta.get("remote")
    return {"location": str(meta.get("location") or ""), "remote": None if remote is None else bool(remote)}


def job_eligibility(
    *,
    jd: str = "",
    meta: dict[str, Any] | None = None,
    modal: str = "",
    min_inr_lpa: float = 25.0,
    floors: ForeignFloors | None = None,
) -> dict[str, Any]:
    return eligibility_summary(
        combined_salary_text(jd=jd, meta=meta, modal=modal),
        min_inr_lpa=min_inr_lpa,
        floors=floors,
        **job_where(meta),
    )


def is_job_salary_eligible(
    *,
    jd: str = "",
    meta: dict[str, Any] | None = None,
    modal: str = "",
    min_inr_lpa: float = 25.0,
    floors: ForeignFloors | None = None,
) -> bool:
    text = combined_salary_text(jd=jd, meta=meta, modal=modal)
    return is_salary_eligible(text, min_inr_lpa=min_inr_lpa, floors=floors, **job_where(meta))[0]


def floors_from_config(config: Any) -> ForeignFloors:
    """Foreign-pay floors from ``compensation``; defaults when the config has none."""
    comp = getattr(config, "compensation", None)
    remote = getattr(comp, "remote_foreign", None)
    if remote is None:
        return ForeignFloors(fx_to_inr=getattr(comp, "fx_to_inr", None))
    return ForeignFloors(
        remote_currency=remote.currency,
        remote_floor=remote.floor,
        abroad=dict(comp.abroad_floors),
        fx_to_inr=dict(comp.fx_to_inr),
    )


# Naukri cards write pay as "15-25 Lacs PA" or "50,000-2.5 Lacs PA"; only the upper bound matters.
_NAUKRI_CARD_MAX = re.compile(rf"{_DASH}\s*([\d.]+)\s*Lacs?\b", re.I)


def salary_skip_reason(config: Any, *, meta: dict[str, Any] | None = None, jd: str = "") -> str | None:
    """Why this job pays too little to apply to, or None to go ahead (unknown pay goes ahead)."""
    app = config.application
    meta = dict(meta or {})
    if not app.skip_ineligible_salary or meta.get("approved"):
        return None
    card = _NAUKRI_CARD_MAX.search(str(meta.get("salary") or ""))
    if card:
        meta["listed_salary"] = f"₹{card.group(1)}L"
    ok, reason = is_salary_eligible(
        combined_salary_text(jd=jd, meta=meta),
        min_inr_lpa=app.min_inr_salary_lpa,
        floors=floors_from_config(config),
        **job_where(meta),
    )
    return None if ok else reason
