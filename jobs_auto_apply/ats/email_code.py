"""Read the security code Greenhouse mails to the applicant after a submit.

The mailbox is ``user.email`` (Gmail, over IMAP) with the app password that also sends HN mail.
It is opened read-only, and only messages from Greenhouse's own senders that arrived after the
submit are read. Codes are never logged.
"""

from __future__ import annotations

import asyncio
import email
import email.policy
import imaplib
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr

from ..config import AppConfig
from .boards import html_to_text
from .hn_email import app_password

logger = logging.getLogger("job_apply")

_IMAP_HOST = "imap.gmail.com"
_SENDER_DOMAINS = ("greenhouse-mail.io", "greenhouse.io")
_CLOCK_SKEW = 15  # seconds the mail server's clock may be behind ours
# "Copy and paste this code into the security code field on your application: AbC12dEf"
_CODE_RE = re.compile(r"\bcode\b[^:]{0,120}:\s*([A-Za-z0-9]{6,10})\b", re.I)


def is_greenhouse_sender(header: str) -> bool:
    domain = parseaddr(header or "")[1].rpartition("@")[2].lower()
    return any(domain == d or domain.endswith(f".{d}") for d in _SENDER_DOMAINS)


def extract_code(msg: EmailMessage) -> str:
    """The code in a Greenhouse security-code mail, or "" when the mail is something else."""
    if not is_greenhouse_sender(str(msg["From"] or "")) or "code" not in str(msg["Subject"] or "").lower():
        return ""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = html_to_text(text)
    found = _CODE_RE.search(" ".join(text.split()))
    return found.group(1) if found else ""


def pick_code(found: list[tuple[str, str]], company: str) -> str:
    """Code from (subject, code) pairs, newest first. Several jobs may be waiting at once: the mail
    that names the company wins; one that does not is used only when it is the only mail."""
    squash = re.compile(r"[^a-z0-9]")
    want = squash.sub("", company.lower())
    for subject, code in found:
        if want and want in squash.sub("", subject.lower()):
            return code
    return found[0][1] if len(found) == 1 else ""


def _fetch(user: str, password: str, since: float) -> list[tuple[str, str]]:
    day = (datetime.fromtimestamp(since, UTC) - timedelta(days=1)).strftime("%d-%b-%Y")
    out: list[tuple[str, str]] = []
    with imaplib.IMAP4_SSL(_IMAP_HOST, timeout=30) as imap:
        imap.login(user, password)
        imap.select("INBOX", readonly=True)
        _, data = imap.search(None, "SINCE", day, "FROM", '"greenhouse"')
        for num in reversed((data[0] or b"").split()[-10:]):
            _, parts = imap.fetch(num, "(INTERNALDATE BODY.PEEK[])")
            head, raw = next((p for p in parts if isinstance(p, tuple)), (b"", b""))
            # INTERNALDATE may come before or after the body in the reply.
            meta = head + b" ".join(p for p in parts if isinstance(p, bytes))
            arrived = imaplib.Internaldate2tuple(meta)
            if arrived is None or time.mktime(arrived) < since - _CLOCK_SKEW:
                continue
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            code = extract_code(msg)
            if code:
                out.append((str(msg["Subject"]), code))
    return out


async def wait_for_code(config: AppConfig, company: str, since: float, *, timeout_s: int = 120) -> str:
    """The code mailed after ``since`` (epoch seconds), or "" when none arrives or mail is not set up."""
    password = app_password(config)
    if not password:
        logger.info("Greenhouse asks for an emailed code. Set GMAIL_APP_PASSWORD to have it read for you.")
        return ""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            code = pick_code(await asyncio.to_thread(_fetch, config.user.email, password, since), company)
            if code:
                return code
        except imaplib.IMAP4.abort as exc:  # dropped connection: try again
            logger.info("Mailbox connection dropped: %s", exc)
        except imaplib.IMAP4.error as exc:
            logger.warning("Mailbox refused %s (%s). Check the app password and IMAP.", config.user.email, exc)
            return ""
        except OSError as exc:
            logger.info("Mailbox not reachable: %s", exc)
        if time.monotonic() >= deadline:
            logger.info("No Greenhouse code mail for %s within %ds", company, timeout_s)
            return ""
        await asyncio.sleep(5)
