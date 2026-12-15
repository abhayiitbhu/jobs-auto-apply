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
from typing import Any

from ..company_budget import release, try_claim
from ..config import AppConfig
from ..job_selection import company_limit_applies, load_applied_companies
from ..utils import company_key, job_key, load_applied_jobs, save_applied_job, should_skip_company
from .boards import html_to_text
from .http import get_json
from .manual import load_manual, remove_manual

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


def role_from_header(header: str) -> str:
    """ "Acme | Senior Backend Engineer | REMOTE" -> "Senior Backend Engineer"."""
    parts = [p.strip() for p in header.split("|")]
    return parts[1][:120] if len(parts) > 1 else ""


_SIDE_ROLE = re.compile(r"part[- ]?time|intern|student|junior|\bcontract", re.I)


def pick_role(config: AppConfig, header: str) -> str:
    """The role to apply for when a post lists several: the first full-time one your role filter wants."""
    from .discover import title_wanted

    for segment in header.split("|")[1:]:
        for role in re.split(r",|;|/|\s+or\s+|\s+and\s+", segment):
            role = role.strip()
            if len(role) > 3 and not _SIDE_ROLE.search(role) and title_wanted(config, role):
                return role[:120]
    return role_from_header(header)


def email_leads(config: AppConfig) -> list[tuple[str, dict[str, Any]]]:
    """(manual key, item) for HN posts with an address that have not been mailed yet."""
    done = load_applied_jobs(config.applied_jobs_path, include_deferred=False)
    mailed: set[str] = set()
    if company_limit_applies(config, SOURCE):
        for source in (SOURCE, "ats"):
            mailed |= load_applied_companies(config.applied_jobs_path, source=source)
    leads = []
    for key, item in load_manual(config.base_dir).items():
        if item.get("source") != SOURCE or job_key(SOURCE, key.split(":", 1)[-1]) in done:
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


def build_message(config: AppConfig, *, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{config.user.name} <{config.user.email}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(f"{body.strip()}\n\n{signature(config)}\n")
    resume = config.resume_path
    msg.add_attachment(resume.read_bytes(), maintype="application", subtype="pdf", filename=resume.name)
    return msg


def _post_text(post_id: str) -> str:
    try:
        payload = get_json(_HN_ITEM.format(id=post_id)) or {}
    except Exception as exc:  # the stored note still has the address
        logger.debug("HN post %s unreadable: %s", post_id, exc)
        return ""
    return html_to_text(str(payload.get("text") or ""))


def _send(config: AppConfig, password: str, msg: EmailMessage) -> None:
    with smtplib.SMTP_SSL(_SMTP_HOST, 465, timeout=60) as smtp:
        smtp.login(config.user.email, password)
        smtp.send_message(msg)


def send_hn_emails(config: AppConfig) -> int:
    """Mail up to today's remaining limit of HN posts; returns how many were sent."""
    from ..llm_answers import generate_hn_email_llm
    from ..pacing import applied_today, record_applied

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
    for key, item in leads:
        if sent >= room:
            break
        post_id = key.split(":", 1)[-1]
        post = _post_text(post_id) or str(item.get("note") or "")
        to = pick_address(post) or pick_address(str(item.get("note") or ""))
        company = str(item.get("company") or "")
        role = pick_role(config, str(item.get("title") or ""))
        # "HN post" stands in for a company name that could not be read: not one employer.
        employer = "" if company == "HN post" else company
        if company_limit_applies(config, SOURCE) and company_key(employer) in mailed:
            continue
        claim, reason = try_claim(config, source=SOURCE, company=employer, title=role)
        if claim is None:
            logger.info("HN: not emailing %s, company budget: %s", company, reason)
            continue
        body = generate_hn_email_llm(config, company=company, role=role, post=post)
        try:
            if not body:
                logger.warning("HN: no note written for %s, will try again next run", company)
                continue
            subject = f"Application: {role or 'Software Engineer'} ({config.user.name}, via HN Who is hiring)"
            msg = build_message(config, to=to, subject=subject, body=body)
            if config.application.dry_run:
                logger.info("[DRY RUN] Would email %s about %s @ %s:\n%s", to, role, company, body)
                continue
            try:
                _send(config, password, msg)
            except smtplib.SMTPAuthenticationError as exc:
                logger.warning(
                    "HN: Gmail refused the login for %s (%s). Check the app password.", config.user.email, exc
                )
                return sent
            except (smtplib.SMTPException, OSError) as exc:
                logger.warning("HN: could not email %s about %s: %s", to, company, exc)
                continue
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
        sent += 1
        logger.info("Applied by email: %s @ %s, sent to %s", role or "role", company, to)
    return sent
