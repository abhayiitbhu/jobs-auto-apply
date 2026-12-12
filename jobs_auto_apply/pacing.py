"""Human-like pacing for apply runs: jittered gaps, occasional breaks, daily cap.

Applied centrally in ``_apply_job_with_retries`` so every platform (and every
parallel worker) shares one per-platform throttle instead of firing at once.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from datetime import date
from pathlib import Path

from playwright.async_api import Page

from .apply_runner import ApplyBatchStopped

logger = logging.getLogger("job_apply")

_locks: dict[str, asyncio.Lock] = {}
_next_start: dict[str, float] = {}
_started: dict[str, int] = {}


class DailyCapReached(ApplyBatchStopped):
    """Per-platform daily apply cap hit; stop to avoid a bot flag."""


def _lock(platform: str) -> asyncio.Lock:
    return _locks.setdefault(platform, asyncio.Lock())


def _counter_path(config) -> Path:
    return Path(config.base_dir) / "data" / "daily_applies.json"


def _load(config) -> dict:
    path = _counter_path(config)
    try:
        data = json.loads(path.read_text())
    except Exception:
        data = {}
    if data.get("date") != date.today().isoformat():
        data = {"date": date.today().isoformat(), "counts": {}}
    return data


def applied_today(config, platform: str) -> int:
    return int(_load(config).get("counts", {}).get(platform, 0))


def record_applied(config, platform: str) -> None:
    data = _load(config)
    counts = data.setdefault("counts", {})
    counts[platform] = int(counts.get(platform, 0)) + 1
    path = _counter_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


async def pace_before_apply(config, platform: str) -> None:
    """Block until this platform may start another apply. Raises DailyCapReached."""
    app = config.application
    cap = int((getattr(app, "daily_caps", {}) or {}).get(platform, getattr(app, "daily_cap_per_platform", 0)) or 0)
    if cap > 0 and applied_today(config, platform) >= cap:
        raise DailyCapReached(f"{platform}: daily cap {cap} reached")

    lo = max(0, app.delay_seconds_min)
    hi = max(lo, app.delay_seconds_max)
    if hi <= 0:
        return
    async with _lock(platform):
        n = _started.get(platform, 0) + 1
        _started[platform] = n
        gap = random.uniform(lo, hi)
        every = int(getattr(app, "break_every_n_jobs", 0) or 0)
        if every > 0 and n % every == 0:
            gap += random.uniform(app.break_seconds_min, max(app.break_seconds_min, app.break_seconds_max))
            logger.info("%s: taking a longer break (%.0fs) after %d jobs", platform, gap, n)
        now = time.monotonic()
        start_at = max(now, _next_start.get(platform, 0.0))
        _next_start[platform] = start_at + gap
        wait = start_at - now
    if wait > 0:
        await asyncio.sleep(wait)


_BLOCK_RE = re.compile(
    r"verify you are human|unusual (traffic|activity)|temporarily restricted|"
    r"automated \(bot\)|too many requests|are you a robot|"
    r"access (to this page )?(has been )?denied",
    re.I,
)


class PlatformBlocked(ApplyBatchStopped):
    """Platform served a bot-check / block page; stop immediately and cool off."""


async def raise_if_blocked(page: Page, platform: str) -> None:
    try:
        if page.is_closed():
            return
        text = await page.title()
        try:
            # Block pages are short; skip long pages (JDs/forms) that merely mention these words.
            body = await page.locator("body").inner_text(timeout=2000)
            if len(body) < 1500:
                text += " " + body
        except Exception:
            pass
    except Exception:
        return
    m = _BLOCK_RE.search(text)
    if m:
        raise PlatformBlocked(
            f"{platform}: block/bot-check page detected ({m.group(0)!r}); stopping. Wait several hours before retrying."
        )
