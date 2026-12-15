"""Remember jobs a run skipped for JD / salary / role reasons, so later runs skip them before opening the page.

Skips used to leave no trace: every cycle re-listed the same jobs, reopened each detail page,
re-scored the JD and skipped them again. The ledger (``skipped_jobs.json``, next to
``applied_jobs.json``) keeps the decision keyed by job key, tagged with a fingerprint of the
rules that made it. Changing a rule (profile skip lists, JD cutoff, salary floor, resume file)
changes the fingerprint, so stale skips are re-evaluated. Entries also expire after ``TTL_DAYS``
because a posting's JD can change.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("job_apply")

LEDGER_NAME = "skipped_jobs.json"
TTL_DAYS = 14

_lock = threading.Lock()


def ledger_path(applied_jobs_path: Path) -> Path:
    return Path(applied_jobs_path).parent / LEDGER_NAME


def rules_fingerprint(config: Any) -> str:
    """Hash of every setting that decides a JD / salary / role skip. Any change re-evaluates skips."""
    profile = getattr(config, "profile", None)
    compensation = getattr(config, "compensation", None)
    application = getattr(config, "application", None)
    try:
        # Content, not mtime: a resume re-sync may rewrite the same file.
        resume_sig = hashlib.sha256(config.resume_path.read_bytes()).hexdigest()
    except Exception:
        resume_sig = "none"
    instahyre = getattr(getattr(config, "instahyre", None), "filters", None)
    parts = {
        "profile": asdict(profile) if is_dataclass(profile) else str(profile),
        "compensation": asdict(compensation) if is_dataclass(compensation) else str(compensation),
        "min_jd_score": getattr(application, "min_jd_score", None),
        "skip_ineligible_salary": getattr(application, "skip_ineligible_salary", None),
        "skip_location_blocked": getattr(application, "skip_location_blocked", None),
        "min_inr_salary_lpa": getattr(application, "min_inr_salary_lpa", None),
        "instahyre_experience": [
            getattr(instahyre, "experience_min", None),
            getattr(instahyre, "experience_max", None),
        ],
        "resume": resume_sig,
        "claude_fit_check": getattr(getattr(config, "ats", None), "claude_fit_check", None),
    }
    blob = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _read(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (json.JSONDecodeError, OSError):
        logger.warning("Invalid %s - ignoring skip ledger", path.name)
        return {}
    skipped = payload.get("skipped") if isinstance(payload, dict) else None
    return skipped if isinstance(skipped, dict) else {}


def _fresh(entry: dict[str, Any], now: datetime) -> bool:
    try:
        at = datetime.fromisoformat(str(entry.get("at", "")))
    except ValueError:
        return False
    return now - at < timedelta(days=TTL_DAYS)


def skipped_keys(applied_jobs_path: Path, fingerprint: str) -> set[str]:
    """Job keys skipped under these exact rules and not yet expired."""
    now = datetime.now(timezone.utc)
    return {
        key
        for key, entry in _read(ledger_path(applied_jobs_path)).items()
        if isinstance(entry, dict) and entry.get("fingerprint") == fingerprint and _fresh(entry, now)
    }


def remember_skip(applied_jobs_path: Path, key: str, reason: str, fingerprint: str) -> None:
    """Record a skip. Also drops entries that expired or were made under older rules."""
    if not key:
        return
    path = ledger_path(applied_jobs_path)
    now = datetime.now(timezone.utc)
    with _lock:
        skipped = {
            k: v
            for k, v in _read(path).items()
            if isinstance(v, dict) and v.get("fingerprint") == fingerprint and _fresh(v, now)
        }
        skipped[key] = {"reason": reason, "fingerprint": fingerprint, "at": now.isoformat()}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".skipped_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"skipped": skipped}, handle, indent=2)
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


def known_skips(config: Any) -> set[str]:
    """Keys skipped under the current rules. Best-effort: the ledger is only a cache."""
    try:
        return skipped_keys(config.applied_jobs_path, rules_fingerprint(config))
    except Exception as exc:
        logger.debug("Skip ledger unreadable: %s", exc)
        return set()


def unknown_only(config: Any, jobs: list[Any]) -> list[Any]:
    """Drop jobs already skipped under the current rules. A job the user approved always stays."""
    from .utils import job_key

    known = known_skips(config)
    kept = [j for j in jobs if j.meta.get("approved") or job_key(j.source, j.job_id) not in known]
    if len(kept) < len(jobs):
        logger.info("Skipped %d job(s) already rejected under the same rules (skip ledger)", len(jobs) - len(kept))
    return kept


def remember_key(config: Any, key: str, reason: str) -> None:
    """Record a skip under the current rules. Never fails a run."""
    try:
        remember_skip(config.applied_jobs_path, key, reason, rules_fingerprint(config))
    except Exception as exc:
        logger.warning("Could not record skip for %s: %s", key, exc)


def remember(config: Any, job: Any, reason: str) -> None:
    """Record that ``job`` was skipped for ``reason`` under the current rules."""
    from .utils import job_key

    remember_key(config, job_key(job.source, job.job_id), reason)
