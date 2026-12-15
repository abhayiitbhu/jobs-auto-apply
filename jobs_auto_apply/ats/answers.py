"""Answers for ATS application forms.

Profile basics (name, links, location, employer) are answered here directly. Every other
question goes through the shared pipeline (saved memory, config facts, RAG, LLM). Choice
answers are mapped onto the form's own option text. Salary questions are kept away from
the shared pipeline (its figures are lakhs): pay_policy answers them from the job's posted
range and location, in the currency the form asks for.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..answers.labels import is_why_company_question
from ..config import AppConfig
from ..cookies import split_name
from ..utils import JobListing

logger = logging.getLogger("job_apply")

CHOICE_KINDS = ("select", "radio", "checkbox_group")

_SALARY_RE = re.compile(r"salary|compensation|pay (expectation|range)|expected (pay|ctc)|\bctc\b|desired pay", re.I)
_SKIP_RE = re.compile(
    r"\bgender|\brace\b(?!\s+conditions?)|\bracial\b|\bethnic|\bhispanic\b|\bveterans?\b|\bdisabilit|\bpronouns?\b"
    r"|sexual orientation|\btransgender\b|\bdemographic",
    re.I,
)
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\s*(legal\s+)?first\s*name", re.I), "first"),
    (re.compile(r"^\s*(legal\s+)?last\s*name|^\s*surname|family name", re.I), "last"),
    (re.compile(r"^\s*(full\s+)?(legal\s+)?(full\s+)?name\s*\*?\s*$", re.I), "name"),
    (re.compile(r"preferred (first )?name|name you.d prefer", re.I), "first"),
    (re.compile(r"^\s*e-?mail", re.I), "email"),
    (re.compile(r"^\s*(phone|mobile|telephone)", re.I), "phone"),
    (re.compile(r"linkedin", re.I), "linkedin"),
    (re.compile(r"github", re.I), "github"),
    (re.compile(r"portfolio|personal (web)?site|^\s*website", re.I), "website"),
    (
        re.compile(
            r"(current|most recent|present|latest)\b.{0,25}\b(company|employer)|^\s*(company|employer|organi[sz]ation)\s*\*?\s*$",
            re.I,
        ),
        "employer",
    ),
    (re.compile(r"(current|most recent|latest|present) (job )?title|^\s*job title", re.I), "job_title"),
    (re.compile(r"country of residence|which country|current country|country\s*\*?\s*$", re.I), "country"),
    (re.compile(r"^\s*(current )?(location|city)\b|where are you (currently )?(located|based)", re.I), "location"),
)


_DECLINE_RE = re.compile(
    r"decline|prefer not|rather not|don.?t wish|do not wish|choose not|not to (say|disclose|answer|self)"
    r"|i don.?t want to",
    re.I,
)


def decline_option(options: list[str]) -> str | None:
    """The "I prefer not to say" option of a self-identification question, if it has one."""
    return next((o for o in options if _DECLINE_RE.search(o)), None)


_AUTH_RE = re.compile(
    r"(authori[sz]ed|authori[sz]ation|eligible|right|permitted|permission|legally able) to work|work (authori[sz]ation|permit)"
    r"|legally authori[sz]ed\b",
    re.I,
)
_SPONSOR_RE = re.compile(r"sponsor", re.I)
# "... in your country of residence", "... in the country you are residing in / currently live in".
_RESIDENCE_RE = re.compile(
    r"country of (your )?(current )?residence"
    r"|country (that |where |in which )?(you |you're )(are )?(currently )?(resid|liv|based)",
    re.I,
)
# "authorized to work ... without sponsorship" asks about authorization, not about needing a visa.
_WITHOUT_SPONSOR_RE = re.compile(r"\bwithout\s+(?:\w+\s+){0,3}sponsor", re.I)
# Overall experience, not one skill: "total years of experience", "years of relevant experience",
# "how many years of experience do you have in this role".
_TOTAL_YEARS_RE = re.compile(
    r"total (years|yrs)|years of (relevant |professional |work |industry |overall |software )?experience\s*"
    r"(do you have)?\s*(in this (specific )?(job|role|field|position)( field| area)?)?\s*\??\s*\*?\s*$"
    r"|years of experience as an? (software |backend |back-end |full[- ]?stack )?(engineer|developer)",
    re.I,
)
# Questions that ask whether a person or a program is applying. They are there to catch
# automation, so they are never answered by it: the job goes to the apply-by-hand list.
_BOT_LABEL_RE = re.compile(
    r"\bare you (a |an )?(human|person|robot|bot|llm|ai\b|language model)"
    r"|if you are (a |an )?(human|not human|bot|robot|llm|ai\b)|\bnot (a )?human\b",
    re.I,
)
_BOT_OPTION_RE = re.compile(r"\b(i am|i'm) (a |an )?(human|person|robot|bot|ai agent|llm)", re.I)
_HEARD_RE = re.compile(r"how did you (hear|find|learn|come across)|where did you (hear|find|see)|referral source", re.I)
_HEARD_PREFERENCES = ("job board", "hacker news", "online", "website", "internet", "other")


def heard_answer(options: list[str]) -> str:
    """Where the posting was found: a public job board (true for every source used here)."""
    if not options:
        return "Online job board"
    for want in _HEARD_PREFERENCES:
        for option in options:
            if want in option.lower():
                return option
    return ""


_COUNTRIES: dict[str, tuple[str, ...]] = {
    "united states": ("united states", "u.s.", "usa", "u.s.a", "us", "america"),
    "united kingdom": ("united kingdom", "uk", "u.k.", "britain", "england", "scotland"),
    "european union": ("european union", "eu", "eea", "europe"),
    "canada": ("canada",),
    "australia": ("australia",),
    "new zealand": ("new zealand",),
    "india": ("india",),
    "germany": ("germany",),
    "france": ("france",),
    "netherlands": ("netherlands", "holland"),
    "ireland": ("ireland",),
    "spain": ("spain",),
    "portugal": ("portugal",),
    "poland": ("poland",),
    "sweden": ("sweden",),
    "switzerland": ("switzerland",),
    "singapore": ("singapore",),
    "japan": ("japan",),
    "united arab emirates": ("united arab emirates", "uae", "dubai", "abu dhabi"),
    "israel": ("israel",),
    "brazil": ("brazil",),
    "mexico": ("mexico",),
    "philippines": ("philippines",),
}


_IN_US_RE = re.compile(r"\b(?:[Ii]n|[Ww]ithin|[Ff]or)\s+US(?![A-Za-z])")


def _countries_in(text: str, *, after_preposition: bool = False) -> set[str]:
    """Countries named in a text. In question wording only "in/within/for <country>" counts,
    so "let us know" does not read as the US."""
    low = f" {(text or '').lower()} "
    lead = r"\b(?:in|within|for)\s+(?:the\s+)?" if after_preposition else r"(?<![a-z])"
    found = set()
    for country, aliases in _COUNTRIES.items():
        for alias in aliases:
            if after_preposition and alias == "us":
                # "work for us" is the company: the country is "the us" or a capital "US".
                if re.search(r"\bthe\s+us(?![a-z])", low) or _IN_US_RE.search(text or ""):
                    found.add(country)
                    break
                continue
            if re.search(rf"{lead}{re.escape(alias)}(?![a-z])", low):
                found.add(country)
                break
    return found


def work_auth_answer(label: str, job_location: str, authorized: list[str]) -> str | None:
    """Truthful Yes/No to "authorized to work in ..." and "need sponsorship ..." questions.

    The country is the one the question names, else the job's location. None when it is
    unclear (a worldwide remote role, a country not listed): the question is then left for you.
    """
    without = bool(_WITHOUT_SPONSOR_RE.search(label))
    is_auth = bool(_AUTH_RE.search(label)) or without
    is_sponsor = bool(_SPONSOR_RE.search(label)) and not without
    if not (is_auth or is_sponsor):
        return None
    if _RESIDENCE_RE.search(label):
        # Where you live, not where the job is: you can work there without a visa.
        return "No" if is_sponsor else "Yes"
    targets = _countries_in(label, after_preposition=True) or _countries_in(job_location)
    if not targets:
        return None
    mine = {c for name in authorized for c in _countries_in(name)}
    ok = targets <= mine
    if is_sponsor:
        return "No" if ok else "Yes"
    return "Yes" if ok else "No"


def is_demographic(label: str) -> bool:
    return bool(_SKIP_RE.search(label))


def is_salary(label: str) -> bool:
    return bool(_SALARY_RE.search(label))


def is_bot_check(field: dict[str, Any]) -> bool:
    """A "human or bot?" question, by its wording or by its options."""
    return bool(_BOT_LABEL_RE.search(field.get("label") or "")) or any(
        _BOT_OPTION_RE.search(str(o)) for o in field.get("options") or []
    )


def profile_values(config: AppConfig) -> dict[str, str]:
    from ..profile_data import load_resume_facts

    facts = None
    try:
        facts = load_resume_facts(config.base_dir)
    except Exception as exc:  # missing or unreadable resume_facts.yaml
        logger.debug("resume facts unavailable: %s", exc)
    latest = (facts.experience[0] if facts and facts.experience else {}) or {}
    first, last = split_name(config.user.name)
    address = getattr(config, "address", None)
    city = getattr(address, "city", "") or ""
    country = getattr(address, "country", "") or ""
    location = ", ".join(x for x in (city, country) if x) or (facts.location if facts else "")
    phone = config.user.phone
    code = (config.user.phone_country_code or "").strip()
    if code and phone and not phone.startswith("+"):
        phone = f"{code}{phone}"
    return {
        "first": first,
        "last": last,
        "name": config.user.name,
        "email": config.user.email,
        "phone": phone,
        "linkedin": config.user.linkedin,
        "github": config.user.github,
        "website": config.user.github or config.user.linkedin,
        "employer": str(latest.get("company") or ""),
        "job_title": str(latest.get("title") or ""),
        "country": country,
        "location": location,
    }


def direct_answer(label: str, values: dict[str, str]) -> str | None:
    for pattern, key in _RULES:
        if pattern.search(label):
            return values.get(key) or None
    return None


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9+]+", (text or "").lower()))


def match_option(answer: str, options: list[str]) -> str | None:
    """The form option an answer means: exact, then prefix, then containment, then yes/no."""
    if not answer or not options:
        return None
    want = _norm(answer)
    normed = [(_norm(o), o) for o in options]
    for n, o in normed:
        if n == want:
            return o
    first = want.split(" ", 1)[0]
    if first in ("yes", "no"):
        for n, o in normed:
            if n.split(" ", 1)[0] == first:
                return o
    for n, o in normed:
        if n and (n.startswith(want + " ") or want.startswith(n + " ")):
            return o
    for n, o in normed:
        if n and (f" {want} " in f" {n} " or f" {n} " in f" {want} "):
            return o
    return None


async def resolve_fields(
    config: AppConfig, job: JobListing, fields: list[dict[str, Any]]
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """(answers by label, required fields left unanswered). Optional misses are simply left blank."""
    from ..application_questions import resolve_question_answers

    values = profile_values(config)
    authorized = config.ats.work_authorized_countries or [values["country"]]
    job_location = str(getattr(job, "meta", {}).get("location") or "")
    answers: dict[str, str] = {}
    ask: list[dict[str, Any]] = []
    for field in fields:
        label = field["label"]
        if is_demographic(label):
            # Never guessed about the person: a required one is declined, and with no decline
            # option the job goes to the apply-by-hand list.
            if field.get("required"):
                decline = decline_option(field.get("options") or [])
                if decline:
                    answers[label] = decline
            continue
        if is_bot_check(field):
            continue  # never answered here; a required one sends the job to the apply-by-hand list
        if _AUTH_RE.search(label) or _SPONSOR_RE.search(label):
            # Never from saved answers: those were given on Indian forms and mean "in India".
            auth = work_auth_answer(label, job_location, authorized)
            if auth:
                answers[label] = auth
            continue
        if _HEARD_RE.search(label):
            heard = heard_answer(field.get("options") or [])
            if heard:
                answers[label] = heard
            continue
        if is_salary(label):
            from ..pay_policy import ats_salary_answer

            pay = ats_salary_answer(config, job, label, field)
            if pay:
                answers[label] = pay
            continue
        if _TOTAL_YEARS_RE.search(label) and getattr(config.profile, "years_experience", 0):
            answers[label] = str(config.profile.years_experience)
            continue
        direct = direct_answer(label, values)
        if direct:
            answers[label] = direct
        elif field.get("required") or is_why_company_question(label):
            ask.append(field)  # an optional "why you / why us" answer still helps get a call
        # Optional and not a profile basic (prefix, suffix, referrer...): left blank, no LLM call.

    if ask:
        resolved = await resolve_question_answers(
            config, job, job.description, ask, interactive=False, defer_new=True, verify_free_text=True
        )
        answers.update({k: v for k, v in resolved.items() if v})

    missing: list[dict[str, Any]] = []
    for field in fields:
        label = field["label"]
        answer = answers.get(label, "")
        # A searchable dropdown lists no options until typed into: the form picks from what it shows.
        if answer and field.get("kind") in CHOICE_KINDS and field.get("options"):
            picked = match_option(answer, field.get("options") or [])
            if picked:
                answers[label] = picked
            else:
                logger.info("No option of %r matches %r", label[:60], answer[:40])
                answers.pop(label, None)
        if field.get("required") and not answers.get(label):
            missing.append(field)
    return answers, missing


def defer_for_answers(config: AppConfig, job: JobListing, missing: list[dict[str, Any]]) -> None:
    """Queue the questions we could not answer, and come back to the job once they are answered."""
    from ..pending_questions import queue_unanswered
    from ..run_issues import record_skip
    from ..utils import defer_job_for_run

    # Salary and work-authorization questions never come from saved answers (those mean lakhs
    # and India), so a queued answer would never be used: hand these jobs over instead.
    reason = ""
    if any(is_bot_check(f) for f in missing):
        reason = "asks whether a human or a bot is applying"
    elif any(is_demographic(f["label"]) for f in missing):
        reason = "required self-identification question with no decline option"
    elif any(is_salary(f["label"]) for f in missing):
        reason = "salary question (current pay, which is not told to foreign employers)"
    elif any(_AUTH_RE.search(f["label"]) or _SPONSOR_RE.search(f["label"]) for f in missing):
        reason = "work-authorization question for an unclear country"
    if reason:
        from .manual import add_manual

        add_manual(
            config.base_dir,
            key=f"ats:{job.job_id}",
            url=job.url,
            title=job.title,
            company=job.company,
            reason=reason,
            source=str(getattr(job, "meta", {}).get("ats") or "ats"),
        )
        return
    labels = [f["label"] for f in missing]
    queue_unanswered(
        config.base_dir,
        source=job.source,
        job_title=job.title,
        company=job.company,
        job_url=job.url,
        labels=labels,
        job_id=job.job_id,
        fields_by_label={f["label"]: f for f in missing},
        config=config,
    )
    defer_job_for_run(config.applied_jobs_path, job, reason="need answers")
    record_skip(
        source=job.source, title=job.title, company=job.company, url=job.url, reason="need answers", questions=labels
    )
    logger.info("Deferred %s @ %s: %d question(s) need an answer", job.title, job.company, len(labels))
