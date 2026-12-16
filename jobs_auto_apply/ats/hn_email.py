"""Apply to email-only Hacker News "Who is hiring" posts: a short note from you, resume attached.

Posts come from the apply-by-hand list (``discover.from_hn`` puts them there with the address in
``note``). Mail goes out through Gmail SMTP as ``user.email``, with an app password from the
``GMAIL_APP_PASSWORD`` environment variable or ``ats.gmail_app_password``. A sent post is saved
as applied (``hn:<post id>``) and leaves the list, so no post is mailed twice.
"""

from __future__ import annotations

import logging
import os
import re
import smtplib
from email.message import EmailMessage
from typing import Any, NamedTuple

from ..company_budget import release, try_claim
from ..config import AppConfig
from ..job_selection import company_cap, company_limit_applies, load_applied_companies
from ..utils import JobListing, company_key, job_key, load_applied_jobs, save_applied_job, should_skip_company
from .boards import html_to_text
from .http import get_json
from .manual import hold_manual, load_manual, remove_manual

logger = logging.getLogger("job_apply")

SOURCE = "hn"
_HN_ITEM = "https://hn.algolia.com/api/v1/items/{id}"
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Addresses that read applications, best first; ones that never do are skipped.
_PREFERRED = ("jobs", "careers", "hiring", "apply", "recruit", "talent", "hr", "work")
_NOT_FOR_APPLICATIONS = re.compile(r"^(no-?reply|abuse|privacy|security|support|sales|press|legal|billing)@", re.I)
_SMTP_HOST = "smtp.gmail.com"
# "REMOTE (Europe)", "US only": remote, but not open to someone in India.
_REMOTE_REGION = re.compile(r"\bremote\s*\(([^)]*)\)", re.I)
_OPEN_REGION = re.compile(r"anywhere|global|worldwide|world|india|asia|apac|international", re.I)
_ONLY_ELSEWHERE = re.compile(
    r"\b(us|usa|u\.s\.?|eu|uk|canada|europe|americas?|north america)\b[\s-]*(only|based)\b", re.I
)


def app_password(config: AppConfig) -> str:
    # Google shows app passwords in groups of four ("abcd efgh ijkl mnop").
    return (os.environ.get("GMAIL_APP_PASSWORD", "") or config.ats.gmail_app_password).replace(" ", "").strip()


def pick_address(text: str) -> str:
    """The address in a post most likely to read applications; "" when there is none."""
    found = [e.rstrip(".") for e in _EMAIL_RE.findall(text)]
    usable = [e for e in dict.fromkeys(found) if not _NOT_FOR_APPLICATIONS.search(e)]
    for word in _PREFERRED:
        for address in usable:
            if address.split("@", 1)[0].lower().startswith(word):
                return address
    return usable[0] if usable else ""


def region_ok(header: str) -> bool:
    """False for remote posts limited to a region you are not in."""
    if _ONLY_ELSEWHERE.search(header):
        return False
    return all(_OPEN_REGION.search(m.group(1)) for m in _REMOTE_REGION.finditer(header))


def _plain(segment: str) -> str:
    """Drop "(...)" notes, closed or cut off: "Lead (TS / React" -> "Lead"."""
    return re.sub(r"\s*\([^)]*\)?", "", segment).strip()


def role_from_header(header: str) -> str:
    """ "Acme | Senior Backend Engineer | REMOTE" -> "Senior Backend Engineer"."""
    parts = [p.strip() for p in header.split("|")]
    return _plain(parts[1])[:120] if len(parts) > 1 else ""


_SIDE_ROLE = re.compile(r"part[- ]?time|intern|student|junior|\bcontract", re.I)


def _role_candidates(header: str) -> list[str]:
    """Every role a header lists, in order. "Founding Staff / Principal Engineer" stays one role."""
    from .discover import _ROLE_NOUN_RE

    found: list[str] = []
    for segment in header.split("|")[1:]:
        for piece in re.split(r",|;|\s+or\s+|\s+and\s+", _plain(segment)):
            parts = [p.strip() for p in piece.split("/")]
            roles = parts if len(parts) > 1 and all(_ROLE_NOUN_RE.search(p) for p in parts) else [piece.strip()]
            found.extend(r for r in roles if len(r) > 3 and not _SIDE_ROLE.search(r))
    return found


def _role_score(config: AppConfig, role: str) -> int:
    """How well a role fits the profile: keep keywords weigh most, then target roles and required terms."""
    low = role.lower()
    profile = config.profile

    def hits(terms: list[str]) -> int:
        return sum(1 for t in terms if t and re.search(rf"\b{re.escape(t.lower())}\b", low))

    score = 3 * hits(profile.keep_role_keywords) + hits(profile.require_role_keywords)
    score += 4 * sum(1 for t in profile.target_roles if t and t.lower() in low)
    return score


def pick_role(config: AppConfig, header: str) -> str:
    """The role to apply for when a post lists several: the best fit among the full-time ones the filter wants."""
    from .discover import title_wanted

    wanted = [r for r in _role_candidates(header) if title_wanted(config, r)]
    if wanted:
        return max(wanted, key=lambda r: _role_score(config, r))[:120]  # max keeps the first on a tie
    return role_from_header(header)


# Not a salaried engineering job: sales reps, commission-only, unpaid. The model invents experience for these.
_NOT_AN_ENGINEERING_JOB = re.compile(
    r"commission[- ]?(?:only|based)|\b1099\b|\bunpaid\b|equity[- ]only|\bsales\b|account executive"
    r"|business development|\bSDR\b|\bBDR\b|\breseller\b|\baffiliate\b|\brecruiter\b",
    re.I,
)
_COMMISSION_ONLY = re.compile(r"commission[- ]?(?:only|based)|\b1099\b|\bunpaid\b|equity[- ]only", re.I)


# Engineering jobs outside software, AI and data: the profile has no experience in them.
_OTHER_FIELD = re.compile(
    r"network|sysadmin|system administrator|helpdesk|help desk|desktop support|hardware|firmware|embedded"
    r"|mechanical|electrical|civil|chemical|biomedical|\bFPGA\b|\bASIC\b|security analyst|\bSOC\b|devsecops"
    r"|accountant|nurse|physician|clinical|lawyer|marketing|designer|copywriter|customer (?:success|support)",
    re.I,
)


def unfit_post(header: str, post: str) -> bool:
    """True when the post is not a software, AI or data job: sales, commission-only, unpaid, or another field."""
    parts = [p.strip() for p in header.split("|")]
    role = parts[1] if len(parts) > 1 else header  # the company name is not the role
    if _NOT_AN_ENGINEERING_JOB.search(role) or _OTHER_FIELD.search(role):
        return True
    # Commission-only and unpaid are told in the post's opening, not in a sentence about customers.
    if _COMMISSION_ONLY.search(post[:600]):
        return True
    # An odd title ("Member of Technical Staff") is not proof of a non-software role: keep it.
    return False


def email_leads(config: AppConfig) -> list[tuple[str, dict[str, Any]]]:
    """(manual key, item) for HN posts with an address that have not been mailed yet."""
    done = load_applied_jobs(config.applied_jobs_path, include_deferred=False)
    mailed: set[str] = set()
    if company_limit_applies(config, SOURCE):
        for source in (SOURCE, "ats"):
            mailed |= load_applied_companies(config.applied_jobs_path, source=source, cap=company_cap(config))
    leads = []
    for key, item in load_manual(config.base_dir).items():
        if item.get("source") != SOURCE or item.get("hold") or job_key(SOURCE, key.split(":", 1)[-1]) in done:
            continue
        company = str(item.get("company") or "")
        if should_skip_company(company, config.profile.skip_companies) or company_key(company) in mailed:
            continue
        if pick_address(str(item.get("note") or "")) and region_ok(str(item.get("title") or "")):
            leads.append((key, item))
    leads.sort(key=lambda kv: str(kv[1].get("at", "")), reverse=True)
    return leads


def signature(config: AppConfig) -> str:
    user = config.user
    phone = f"{user.phone_country_code} {user.phone}".strip() if user.phone else ""
    lines = [user.name, user.email, phone, user.linkedin, user.github]
    return "\n".join(line for line in lines if line)


_GREETING = re.compile(r"^\s*(?:hi|hello|hey|dear)\b[ ,]*([^\n,:]*)[,:]?\s*\n*", re.I)


def fix_greeting(body: str, *, company: str, post: str) -> str:
    """Keep "Hi Roman," only when the post names Roman and he is not the company; else "Hi,"."""
    m = _GREETING.match(body)
    name = m.group(1).strip() if m else ""
    rest = body[m.end() :] if m else body
    own = {w.lower() for w in re.findall(r"[A-Za-z]+", company)} | {"there", "team", "all", "everyone", "hiring"}
    words = re.findall(r"[A-Za-z]+", name)
    ok = len(words) == 1 and words[0].lower() not in own and re.search(rf"\b{re.escape(words[0])}\b", post)
    return f"Hi {words[0]},\n\n{rest.lstrip()}" if ok else f"Hi,\n\n{rest.lstrip()}"


_SIGNOFF = re.compile(r"^(best|thanks|thank you|regards|best regards|cheers|sincerely)[,.!]?$", re.I)


def strip_signoff(config: AppConfig, body: str) -> str:
    """Remove a closing "Best, <name>" the model added: the signature block follows."""
    own = {v.lower() for v in (config.user.name, config.user.email, config.user.name.split()[0]) if v}
    lines = body.strip().splitlines()
    while lines and (
        not lines[-1].strip() or lines[-1].strip().lower().rstrip(",.") in own or _SIGNOFF.match(lines[-1].strip())
    ):
        lines.pop()
    return "\n".join(lines).strip()


def build_message(config: AppConfig, *, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{config.user.name} <{config.user.email}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(f"{strip_signoff(config, body)}\n\nBest,\n{signature(config)}\n")
    resume = config.resume_path
    msg.add_attachment(resume.read_bytes(), maintype="application", subtype="pdf", filename=resume.name)
    return msg


_REWRITES = 2


def _checked_note(config: AppConfig, *, company: str, role: str, post: str) -> tuple[str | None, list[str]]:
    """(note, claims still untrue after the rewrites). The note is sent only when the list is empty."""
    from ..claim_check import bad_claims
    from ..llm_answers import generate_hn_email_llm

    body = generate_hn_email_llm(config, company=company, role=role, post=post)
    named: list[str] = []  # every claim rejected so far, so a rewrite does not bring one back
    for attempt in range(_REWRITES + 1):
        if not body or body.strip().upper().startswith("SKIP"):
            return body, []
        problems = bad_claims(config, body, ignore=(company, role), source=post)
        if not problems or attempt == _REWRITES:
            return body, problems
        logger.info("HN: rewriting the note to %s: %s", company, "; ".join(problems))
        named = list(dict.fromkeys(named + problems))
        body = generate_hn_email_llm(config, company=company, role=role, post=post, draft=body, fix=named)
    return body, []


def _post_text(post_id: str) -> str:
    try:
        payload = get_json(_HN_ITEM.format(id=post_id)) or {}
    except Exception as exc:  # the stored note still has the address
        logger.debug("HN post %s unreadable: %s", post_id, exc)
        return ""
    return html_to_text(str(payload.get("text") or ""))


def _fit_listing(post_id: str, item: dict[str, Any], *, role: str, post: str) -> JobListing:
    header = str(item.get("title") or "")
    return JobListing(
        job_id=post_id,
        title=role or header,
        company=str(item.get("company") or ""),
        url=str(item.get("url") or ""),
        source=SOURCE,
        description=post,
        meta={"location": header, "remote": "remote" in header.lower()},
    )


def _send(config: AppConfig, password: str, msg: EmailMessage) -> None:
    with smtplib.SMTP_SSL(_SMTP_HOST, 465, timeout=60) as smtp:
        smtp.login(config.user.email, password)
        smtp.send_message(msg)


def send_hn_emails(config: AppConfig) -> int:
    """Mail up to today's remaining limit of HN posts; returns how many were sent."""
    from ..fit_check import FitCheckUnavailable, batch_size, check_fit
    from ..pacing import applied_today

    if not config.ats.hn_email:
        return 0
    leads = email_leads(config)
    if not leads:
        return 0
    password = app_password(config)
    if not password:
        logger.info(
            "HN: %d email-only post(s) waiting. Set GMAIL_APP_PASSWORD or ats.gmail_app_password to send them.",
            len(leads),
        )
        return 0
    if not config.resume_path.exists():
        logger.warning("HN: resume not found at %s, not emailing", config.resume_path)
        return 0

    room = max(0, config.ats.hn_email_daily_limit - applied_today(config, SOURCE))
    sent = 0
    mailed: set[str] = set()
    waiting = iter(leads)
    while sent < room:
        batch = _screened_batch(config, waiting, mailed, size=batch_size(config))
        if not batch:
            break
        try:
            verdicts = check_fit(config, [lead.listing for lead in batch])
        except FitCheckUnavailable as exc:
            logger.warning("Claude fit check unavailable, holding the remaining HN posts for the next run: %s", exc)
            break
        for lead in batch:
            if sent >= room:
                break  # judged fit but not mailed: judged again on the next run
            try:
                sent += _mail_lead(config, password, lead, verdicts, mailed)
            except _LoginRefused:
                return sent
    return sent


class _Lead(NamedTuple):
    key: str
    item: dict[str, Any]
    post: str
    role: str
    listing: JobListing


def _screened_batch(config: AppConfig, waiting, mailed: set[str], *, size: int) -> list[_Lead]:
    """Up to ``size`` posts that pass the local gates (title rules, resume similarity), for one Claude call.

    A post the title rules or the similarity score turn down goes in the skip ledger: it is looked at
    again only when those rules change.
    """
    from ..fit_check import fit_check_enabled
    from ..jd_match import jd_skip_reason
    from ..skip_ledger import known_skips, remember_key
    from .discover import title_wanted

    skipped = known_skips(config)
    batch: list[_Lead] = []
    for key, item in waiting:
        post_id = key.split(":", 1)[-1]
        if job_key(SOURCE, post_id) in skipped:
            continue
        text = _post_text(post_id)
        if not text and fit_check_enabled(config):
            continue  # the stored note holds too little to judge; try again next run
        post = text or str(item.get("note") or "")
        header = str(item.get("title") or "")
        company = str(item.get("company") or "")
        if unfit_post(header, post):
            logger.info("HN: not emailing %s, not an engineering job (sales or commission only)", company)
            continue
        role = pick_role(config, header)
        employer = "" if company == "HN post" else company
        if company_limit_applies(config, SOURCE) and company_key(employer) in mailed:
            continue
        listing = _fit_listing(post_id, item, role=role, post=post)
        reason = "" if not role or title_wanted(config, role) else f"title filter: {role!r}"
        reason = reason or jd_skip_reason(config, role or header, post, meta=listing.meta) or ""
        if reason:
            logger.info("HN: not emailing %s, %s", company, reason)
            remember_key(config, job_key(SOURCE, post_id), reason)
            continue
        batch.append(_Lead(key, item, post, role, listing))
        if len(batch) >= size:
            break
    return batch


def _mail_lead(config: AppConfig, password: str, lead: _Lead, verdicts: dict, mailed: set[str]) -> int:
    """1 when the post was mailed, else 0 (a dry run mails nothing). Raises ``_LoginRefused``."""
    from ..pacing import record_applied
    from ..skip_ledger import remember_key

    key, item, post, role = lead.key, lead.item, lead.post, lead.role
    post_id = lead.listing.job_id
    company = str(item.get("company") or "")
    # "HN post" stands in for a company name that could not be read: not one employer.
    employer = "" if company == "HN post" else company
    if post_id not in verdicts:
        logger.warning("Claude fit check gave no verdict, holding HN post %s @ %s", role, company)
        return 0
    reason = verdicts[post_id]
    if reason:
        logger.info("HN: not emailing %s, %s", company, reason)
        if not config.application.dry_run:
            hold_manual(config.base_dir, key, reason)
        return 0
    if company_limit_applies(config, SOURCE) and company_key(employer) in mailed:
        return 0
    to = pick_address(post) or pick_address(str(item.get("note") or ""))
    claim, reason = try_claim(config, source=SOURCE, company=employer, title=role)
    if claim is None:
        logger.info("HN: not emailing %s, company budget: %s", company, reason)
        return 0
    try:
        body, problems = _checked_note(config, company=company, role=role, post=post)
        if problems:
            reason = f"email draft made untrue claims: {'; '.join(problems)}"
            logger.warning("HN: not emailing %s, %s; will try again next run", company, reason)
            return 0
        if body and body.strip().upper().startswith("SKIP"):
            reason = "note writer: the role does not match the profile"
            logger.info("HN: not emailing %s, %s", company, reason)
            if not config.application.dry_run:
                remember_key(config, job_key(SOURCE, post_id), reason)
            return 0
        if not body:
            logger.warning("HN: no note written for %s, will try again next run", company)
            return 0
        subject = f"Application: {role or 'Software Engineer'} ({config.user.name}, via HN Who is hiring)"
        body = fix_greeting(body, company=company, post=post)
        msg = build_message(config, to=to, subject=subject, body=body)
        if config.application.dry_run:
            logger.info("[DRY RUN] Would email %s about %s @ %s:\n%s", to, role, company, body)
            return 0
        logger.info("HN: emailing %s about %s @ %s:\n%s", to, role, company, body)
        try:
            _send(config, password, msg)
        except smtplib.SMTPAuthenticationError as exc:
            logger.warning("HN: Gmail refused the login for %s (%s). Check the app password.", config.user.email, exc)
            raise _LoginRefused from exc
        except (smtplib.SMTPException, OSError) as exc:
            logger.warning("HN: could not email %s about %s: %s", to, company, exc)
            return 0
        save_applied_job(
            config.applied_jobs_path,
            job_key(SOURCE, post_id),
            {"source": SOURCE, "title": role, "company": company, "url": item.get("url"), "email": to},
        )
        record_applied(config, SOURCE)
        remove_manual(config.base_dir, key)
    finally:
        release(claim)
    if employer:
        mailed.add(company_key(employer))
    logger.info("Applied by email: %s @ %s, sent to %s", role or "role", company, to)
    return 1


class _LoginRefused(Exception):
    """Gmail refused the app password: no further post can be sent this run."""
