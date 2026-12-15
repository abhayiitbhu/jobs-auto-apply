"""Persistent log of jobs that failed to apply for *technical* reasons.

This is distinct from "need answers" skips (a content problem the user can
resolve by answering a question). Technical failures are DOM/automation issues
worth reviewing or retrying later, e.g.:
  - a known answer that could not be clicked/filled (radio/chip/Next disabled)
  - the chatbot/form could not be completed
  - page/browser timeouts or crashes

Entries accumulate across runs (deduped by job key) so the list is maintained
over time. File: data/technical_failures.json
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .run_issues import run_cycle_id

logger = logging.getLogger("job_apply")

_lock = threading.Lock()


def technical_failures_path(base_dir: Path) -> Path:
    return base_dir / "data" / "technical_failures.json"


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"failures": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("failures"), dict):
            return data
    except Exception:
        pass
    return {"failures": {}}


def record_technical_failure(
    base_dir: Path,
    *,
    job_key: str,
    source: str,
    title: str,
    company: str = "",
    url: str = "",
    reason: str,
) -> None:
    """Append/update a technical apply failure, deduped by job_key."""
    if not job_key:
        return
    path = technical_failures_path(base_dir)
    now = datetime.now(timezone.utc).isoformat()
    run = run_cycle_id(source)
    with _lock:
        data = _load(path)
        failures = data["failures"]
        entry = failures.get(job_key)
        if entry is None:
            failures[job_key] = {
                "source": source,
                "title": title,
                "company": company,
                "url": url,
                "reason": reason,
                "first_seen": now,
                "last_seen": now,
                "count": 1,
                "run": run,
            }
        else:
            entry["reason"] = reason
            entry["last_seen"] = now
            # Retries within one run are one failed cycle.
            if entry.get("run") != run:
                entry["count"] = int(entry.get("count", 0)) + 1
                entry["run"] = run
            if company and not entry.get("company"):
                entry["company"] = company
            if url and not entry.get("url"):
                entry["url"] = url
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    logger.info(
        "Recorded technical apply failure [%s]: %s%s (%s)",
        source,
        title[:60],
        f" @ {company}" if company else "",
        reason,
    )


def clear_technical_failure(base_dir: Path, job_key: str) -> bool:
    """Remove a job from the technical-failures log (e.g. once it is applied).

    Returns True if an entry was removed. Used so a job that later succeeds or is
    found already-applied stops lingering as a stale "failure".
    """
    if not job_key:
        return False
    path = technical_failures_path(base_dir)
    with _lock:
        data = _load(path)
        if job_key not in data["failures"]:
            return False
        data["failures"].pop(job_key, None)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    logger.info("Cleared technical failure for %s (now applied/resolved)", job_key)
    return True


def clear_unless_failed_since(base_dir: Path, job_key: str, since: datetime) -> bool:
    """Clear a job's old failure unless this attempt (started at ``since``) logged a fresh one."""
    entry = _load(technical_failures_path(base_dir))["failures"].get(job_key)
    if entry is None or str(entry.get("last_seen", "")) >= since.isoformat():
        return False
    return clear_technical_failure(base_dir, job_key)


def _job_id_from_url(url: str) -> str:
    import re

    m = re.search(r"(\d{6,})(?:\?|$)", url or "")
    return m.group(1) if m else ""


def matching_failures(
    base_dir: Path,
    *,
    source: str,
    url: str = "",
    job_id: str = "",
) -> dict[str, dict[str, Any]]:
    """Return technical-failure entries that refer to the given job.

    Matches by ``job_key`` (``source:job_id``) and, as a fallback, by the numeric
    id embedded in the stored URL — the producer and the single-job test harness
    can derive ``job_id`` differently, so both are checked.
    """
    data = _load(technical_failures_path(base_dir))
    failures = data["failures"]
    wanted_ids = {i for i in (job_id, _job_id_from_url(url)) if i}
    wanted_keys = {f"{source}:{i}" for i in wanted_ids}
    out: dict[str, dict[str, Any]] = {}
    for key, entry in failures.items():
        if entry.get("source") and entry.get("source") != source:
            continue
        if key in wanted_keys:
            out[key] = entry
            continue
        entry_url = str(entry.get("url", ""))
        if entry_url and url and entry_url == url:
            out[key] = entry
            continue
        if wanted_ids and _job_id_from_url(entry_url) in wanted_ids:
            out[key] = entry
    return out


def clear_technical_failures_for_job(
    base_dir: Path,
    *,
    source: str,
    url: str = "",
    job_id: str = "",
) -> list[str]:
    """Remove all technical-failure entries for a job; return the removed keys."""
    path = technical_failures_path(base_dir)
    with _lock:
        data = _load(path)
        failures = data["failures"]
        wanted_ids = {i for i in (job_id, _job_id_from_url(url)) if i}
        wanted_keys = {f"{source}:{i}" for i in wanted_ids}
        removed: list[str] = []
        for key in list(failures.keys()):
            entry = failures[key]
            if entry.get("source") and entry.get("source") != source:
                continue
            entry_url = str(entry.get("url", ""))
            if (
                key in wanted_keys
                or (entry_url and url and entry_url == url)
                or (wanted_ids and _job_id_from_url(entry_url) in wanted_ids)
            ):
                failures.pop(key, None)
                removed.append(key)
        if removed:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
    for key in removed:
        logger.info("Cleared technical failure for %s (resolved via single-job test)", key)
    return removed


# A job whose apply failed in this many cycles is left alone for STUCK_COOLDOWN, then tried once more.
STUCK_AFTER = 2
STUCK_COOLDOWN = timedelta(days=3)


def stuck_job_keys(base_dir: Path, now: datetime | None = None) -> set[str]:
    """Job keys to skip: retrying them every cycle only repeats the same failure."""
    now = now or datetime.now(timezone.utc)
    stuck: set[str] = set()
    for key, entry in _load(technical_failures_path(base_dir))["failures"].items():
        try:
            count = int(entry.get("count", 0))
            last = datetime.fromisoformat(str(entry.get("last_seen", "")))
        except (TypeError, ValueError):
            continue
        if count >= STUCK_AFTER and now - last < STUCK_COOLDOWN:
            stuck.add(key)
    return stuck


# An entry not seen for this long is a job that stopped appearing: nothing will ever clear it.
STALE_AFTER = timedelta(days=14)


def prune_stale_failures(base_dir: Path, now: datetime | None = None) -> int:
    """Drop entries last seen more than STALE_AFTER ago; return how many."""
    cutoff = (now or datetime.now(timezone.utc)) - STALE_AFTER
    path = technical_failures_path(base_dir)
    with _lock:
        data = _load(path)
        stale = []
        for key, entry in data["failures"].items():
            try:
                if datetime.fromisoformat(str(entry.get("last_seen", ""))) < cutoff:
                    stale.append(key)
            except (TypeError, ValueError):
                continue
        for key in stale:
            del data["failures"][key]
        if stale:
            path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
    return len(stale)


def load_technical_failures(base_dir: Path) -> list[dict[str, Any]]:
    prune_stale_failures(base_dir)
    items = list(_load(technical_failures_path(base_dir))["failures"].values())
    items.sort(key=lambda e: str(e.get("last_seen", "")), reverse=True)
    return items


def technical_failures_summary(base_dir: Path) -> str:
    items = load_technical_failures(base_dir)
    if not items:
        return ""
    lines = [f"{len(items)} job(s) have technical apply failures (data/technical_failures.json):"]
    for it in items[:12]:
        where = str(it.get("title", ""))
        if it.get("company"):
            where += f" @ {it['company']}"
        count = it.get("count", 1)
        repeat = f" x{count}" if count and int(count) > 1 else ""
        lines.append(f"  • [{it.get('source')}] {where} — {it.get('reason')}{repeat}")
    if len(items) > 12:
        lines.append(f"  … and {len(items) - 12} more")
    return "\n".join(lines)
