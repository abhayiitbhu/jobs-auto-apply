"""How many roles to apply to at one company, so its recruiters are not flooded.

The budget is shared by every platform, since one talent team reads Naukri, Hirist and
Instahyre alike. It lives in ``company_applies.json`` next to ``applied_jobs.json``, which
the weekly purge wipes, so the budget outlasts the purge. Within
``application.company_window_days``:

- one apply per role: a title already applied to at the company is skipped, because the
  same opening is often posted once per city;
- at most ceil(sqrt(openings)) applies per company, where ``openings`` counts the distinct
  fitting titles seen there, capped at ``application.company_max_per_window``. A startup
  with one fitting role gets one apply; an employer with 50 fitting roles, read by many
  recruiters, gets 8. A cap of 0 drops this window budget; the other two rules stay;
- at most ``application.company_max_per_day`` of those on one day, so they spread out.

``try_claim`` reserves a slot before an apply starts, so parallel workers cannot overshoot;
``save_applied_job`` calls ``note_applied`` once the apply went through.
"""

from __future__ import annotations

import json
import logging
import math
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
        return {"applied": _seed_from_history(applied_jobs_path), "seen": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("Unreadable %s - starting the company budget afresh", path)
        return {"applied": [], "seen": {}}
    cutoff = datetime.now(timezone.utc) - timedelta(days=_KEEP_DAYS)
    data["applied"] = [row for row in data.get("applied", []) if _parse(row["at"]) >= cutoff]
    data["seen"] = {
        company: {title: at for title, at in titles.items() if _parse(at) >= cutoff}
        for company, titles in (data.get("seen") or {}).items()
    }
    return data


def _save(applied_jobs_path: Path, data: dict[str, Any]) -> None:
    path = _store_path(applied_jobs_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data["seen"] = {company: titles for company, titles in data["seen"].items() if titles}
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


def _limits(config) -> tuple[int, int, int]:
    app = config.application
    return (
        int(getattr(app, "company_window_days", 30)),
        int(getattr(app, "company_max_per_window", 10)),
        int(getattr(app, "company_max_per_day", 2)),
    )


def try_claim(config, *, source: str, company: str, title: str) -> tuple[Claim | None, str]:
    """Reserve one apply at ``company`` for ``title``: (claim, "") or (None, why not).

    Also records ``title`` as an opening seen at the company, which grows its budget.
    Pass the claim to ``release`` when the apply is over, whatever its outcome.
    """
    window_days, per_window, per_day = _limits(config)
    employer, role = employer_key(company), role_key(title)
    now = datetime.now(timezone.utc)
    today = now.astimezone().date().isoformat()
    claim = Claim(employer, role, today)
    if not employer:
        return claim, ""

    with _lock:
        data = _load(config.applied_jobs_path)
        seen = data["seen"].setdefault(employer, {})
        if role and (role not in seen or _parse(seen[role]) < now - timedelta(days=1)):
            seen[role] = now.isoformat()
            _save(config.applied_jobs_path, data)

        start = now - timedelta(days=window_days)
        applied = [row for row in data["applied"] if row["company"] == employer and _parse(row["at"]) >= start]
        flying = [c for c in _inflight if c.company == employer]
        if role and role in {row["title"] for row in applied} | {c.title for c in flying}:
            return None, "already applied to this role here"

        openings = len({t for t, at in seen.items() if _parse(at) >= start} | {row["title"] for row in applied})
        if per_window > 0:
            budget = min(per_window, max(1, math.ceil(math.sqrt(openings))))
            used = len(applied) + len(flying)
            if used >= budget:
                return None, f"{used} applied in {window_days}d, budget {budget} for {openings} opening(s)"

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
