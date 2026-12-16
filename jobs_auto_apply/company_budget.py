"""How many roles to apply to at one company, so its recruiters are not flooded.

The budget is shared by every platform, since one talent team reads Naukri, Hirist and
Instahyre alike. It lives in ``company_applies.json`` next to ``applied_jobs.json``, which
the weekly purge wipes, so the budget outlasts the purge. Two rules, no time window:

- one apply per role: a title already applied to at the company is skipped, because the
  same opening is often posted once per city;
- at most ``application.company_max_per_day`` applies on one day, so they spread out.

``try_claim`` reserves a slot before an apply starts, so parallel workers cannot overshoot;
``save_applied_job`` calls ``note_applied`` once the apply went through.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .utils import company_key

logger = logging.getLogger("job_apply")

STORE_NAME = "company_applies.json"
_KEEP_DAYS = 180
_LEGAL_SUFFIX = re.compile(r"(privatelimited|pvtltd|pvt|limited|ltd|llp|inc|gmbh|corp)$")

_lock = threading.Lock()


@dataclass(frozen=True)
class Claim:
    company: str
    title: str
    day: str
    source: str = ""


_inflight: list[Claim] = []


def employer_key(company: str) -> str:
    """Company key without legal suffixes: "Optum Pvt Ltd" and "Optum" are one employer."""
    key = company_key(company or "")
    while True:
        stripped = _LEGAL_SUFFIX.sub("", key)
        if stripped == key or not stripped:
            return key
        key = stripped


def role_key(title: str) -> str:
    """Title without bracketed notes such as a city: "SDE (Pune)" and "SDE" are one role."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", (title or "").lower())
    return re.sub(r"[^a-z0-9]", "", text)


def _store_path(applied_jobs_path: Path) -> Path:
    return Path(applied_jobs_path).parent / STORE_NAME


def _parse(raw: str) -> datetime:
    when = datetime.fromisoformat(raw)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _seed_from_history(applied_jobs_path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(Path(applied_jobs_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    seeded: dict[str, dict[str, Any]] = {}
    for entry in payload.get("history", []) if isinstance(payload, dict) else []:
        if not isinstance(entry, dict) or entry.get("status") != "applied":
            continue
        key = str(entry.get("job_key", ""))
        if key and key not in seeded and entry.get("applied_at"):
            seeded[key] = _row(
                key, entry.get("source", ""), entry.get("company", ""), entry.get("title", ""), str(entry["applied_at"])
            )
    return list(seeded.values())


def _row(job_key: str, source: str, company: str, title: str, at: str) -> dict[str, Any]:
    return {
        "job_key": job_key,
        "source": str(source),
        "company": employer_key(str(company)),
        "title": role_key(str(title)),
        "at": at,
    }


def _load(applied_jobs_path: Path) -> dict[str, Any]:
    path = _store_path(applied_jobs_path)
    if not path.exists():
        return {"applied": _seed_from_history(applied_jobs_path)}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("Unreadable %s - starting the company budget afresh", path)
        return {"applied": []}
    cutoff = datetime.now(timezone.utc) - timedelta(days=_KEEP_DAYS)
    data["applied"] = [row for row in data.get("applied", []) if _parse(row["at"]) >= cutoff]
    return data


def _save(applied_jobs_path: Path, data: dict[str, Any]) -> None:
    path = _store_path(applied_jobs_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data.pop("seen", None)
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")


def note_applied(
    applied_jobs_path: Path,
    *,
    job_key: str,
    source: str,
    company: str,
    title: str,
    when: datetime | None = None,
) -> None:
    """Count a successful apply against its company's budget (once per job key)."""
    if not employer_key(company):
        return
    at = (when or datetime.now(timezone.utc)).isoformat()
    with _lock:
        data = _load(applied_jobs_path)
        if any(row.get("job_key") == job_key for row in data["applied"]):
            return
        data["applied"].append(_row(job_key, source, company, title, at))
        _save(applied_jobs_path, data)


def try_claim(config, *, source: str, company: str, title: str) -> tuple[Claim | None, str]:
    """Reserve one apply at ``company`` for ``title``: (claim, "") or (None, why not).

    Pass the claim to ``release`` when the apply is over, whatever its outcome.
    """
    per_day = int(getattr(config.application, "company_max_per_day", 10))
    employer, role = employer_key(company), role_key(title)
    today = datetime.now(timezone.utc).astimezone().date().isoformat()
    claim = Claim(employer, role, today, source)
    if not employer:
        return claim, ""

    with _lock:
        data = _load(config.applied_jobs_path)
        if not _store_path(config.applied_jobs_path).exists():
            _save(config.applied_jobs_path, data)  # persist the history seed, so the purge cannot erase it
        applied = [row for row in data["applied"] if row["company"] == employer]
        flying = [c for c in _inflight if c.company == employer]
        if role and role in {row["title"] for row in applied} | {c.title for c in flying}:
            return None, "already applied to this role here"

        on_day = sum(1 for row in applied if _parse(row["at"]).astimezone().date().isoformat() == today)
        on_day += sum(1 for c in flying if c.day == today)
        if on_day >= per_day:
            return None, f"{on_day} applied here today"

        _inflight.append(claim)
        return claim, ""


def release(claim: Claim | None) -> None:
    """End a reservation; a successful apply is counted by ``note_applied`` instead."""
    if claim is None:
        return
    with _lock:
        if claim in _inflight:
            _inflight.remove(claim)
