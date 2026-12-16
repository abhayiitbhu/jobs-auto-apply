"""Jobs to finish by hand: a CAPTCHA, an email code, an email-only HN post.

Kept in ``data/ats_manual.json`` and mirrored to ``data/ats_manual.md`` (newest first), so the
list can be opened and worked through like a to-do list.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("job_apply")
_lock = threading.Lock()


def manual_path(base_dir: Path) -> Path:
    return Path(base_dir) / "data" / "ats_manual.json"


def load_manual(base_dir: Path) -> dict[str, dict[str, Any]]:
    path = manual_path(base_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_markdown(path: Path, items: dict[str, dict[str, Any]]) -> None:
    rows = sorted(items.values(), key=lambda r: r.get("at", ""), reverse=True)
    lines = ["# Apply by hand", "", f"{len(rows)} item(s). Newest first.", ""]
    for row in rows:
        lines.append(f"- [{row.get('title') or 'Job'} @ {row.get('company') or '?'}]({row.get('url')})")
        lines.append(f"  - {row.get('reason', '')} · {row.get('source', '')} · {row.get('at', '')[:10]}")
        if row.get("note"):
            lines.append(f"  - {row['note']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def add_manual(
    base_dir: Path,
    *,
    key: str,
    url: str,
    title: str,
    company: str,
    reason: str,
    source: str,
    note: str = "",
) -> bool:
    """Record one item; True if it was new."""
    with _lock:
        items = load_manual(base_dir)
        if key in items:
            return False
        items[key] = {
            "url": url,
            "title": title,
            "company": company,
            "reason": reason,
            "source": source,
            "note": note[:500],
            "at": datetime.now(UTC).isoformat(),
        }
        path = manual_path(base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
        _write_markdown(path.with_suffix(".md"), items)
    logger.info("Apply by hand (%s): %s @ %s — %s", reason, title, company, url)
    return True


def hold_manual(base_dir: Path, key: str, reason: str) -> None:
    """Leave an item for the user: record why, and stop automatic attempts on it."""
    with _lock:
        items = load_manual(base_dir)
        if key not in items:
            return
        items[key].update(reason=reason, hold=True)
        path = manual_path(base_dir)
        path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
        _write_markdown(path.with_suffix(".md"), items)


def remove_manual(base_dir: Path, key: str) -> bool:
    """Drop one item once it is done; True if it was there."""
    with _lock:
        items = load_manual(base_dir)
        if items.pop(key, None) is None:
            return False
        path = manual_path(base_dir)
        path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
        _write_markdown(path.with_suffix(".md"), items)
    return True
