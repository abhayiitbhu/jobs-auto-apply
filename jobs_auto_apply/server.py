"""Long-running HTTP server that re-runs the apply flow on a schedule.

Turns the laptop into a small always-on service: a FastAPI app served by
uvicorn. With ``--platform all`` (or ``cookie``) every enabled platform gets its
own loop, running the same flow as ``python main.py run --platform <name>``:
a slow platform never delays the others, and each one backs off on its own
when it applies to nothing or fails. A shared limit
(``application.max_parallel_platforms``) caps how many browsers run at once.
Only one server may run at a time (``data/serve.lock``).

When Telegram or WhatsApp is enabled in listener mode (``telegram.mode: listener``
or ``whatsapp.mode: listener``), the server also runs that messenger listener as
a second background task — no separate ``telegram-listen`` / ``whatsapp-listen``
process needed. The listener asks pending questions, applies as you reply, and
loops until nothing is left. The scheduled apply cycle and the listener's
re-apply share a single lock, so two browser apply-sessions never run at once.

Endpoints:
  GET  /            → scheduler status (JSON)
  GET  /status      → scheduler status (JSON)
  GET  /health      → liveness probe
  POST /run-now     → trigger an apply cycle immediately (skipped if one is running)
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import threading
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

logger = logging.getLogger("job_apply")

# Longest wait between cycles once nothing has been left to apply to for a while.
MAX_IDLE_INTERVAL_MINUTES = 240


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class SchedulerState:
    config_path: Path
    platform: str
    interval_minutes: int
    verbose: bool
    run_on_start: bool
    is_running: bool = False
    run_count: int = 0
    idle_cycles: int = 0  # consecutive cycles that applied to nothing
    error_count: int = 0
    last_started_at: str | None = None
    last_finished_at: str | None = None
    last_duration_seconds: float | None = None
    last_error: str | None = None
    next_run_at: str | None = None
    listener_active: bool = False
    # set when the last cycle was wasted purely because Chrome's profile was locked,
    # so the scheduler can retry quickly once Chrome is closed instead of waiting.
    chrome_lock_pending: bool = False
    # created once the event loop is running (avoids binding to no loop on 3.9)
    apply_lock: asyncio.Lock | None = None
    # shared by every platform loop: caps how many cycles (browsers) run at once
    slots: asyncio.Semaphore | None = None
    stop_event: asyncio.Event | None = None
    loop_task: asyncio.Task | None = None
    listener_task: asyncio.Task | None = None
    one_off_run_task: asyncio.Task | None = None

    def snapshot(self) -> dict:
        from .cli import server_listener_channel

        channel = server_listener_channel()
        return {
            "platform": self.platform,
            "interval_minutes": self.interval_minutes,
            "is_running": self.is_running,
            "run_count": self.run_count,
            "idle_cycles": self.idle_cycles,
            "error_count": self.error_count,
            "last_started_at": self.last_started_at,
            "last_finished_at": self.last_finished_at,
            "last_duration_seconds": self.last_duration_seconds,
            "last_error": self.last_error,
            "next_run_at": None if self.is_running else self.next_run_at,
            "messenger_listener_active": self.listener_active,
            "messenger_channel": channel,
            # backward compatibility
            "whatsapp_listener_active": self.listener_active,
        }


def acquire_single_instance_lock(path: Path):
    """Hold an exclusive lock on ``path`` for as long as the returned file stays open.

    Returns None when another server already holds it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")  # noqa: SIM115 - must stay open for the process lifetime
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.truncate(0)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def next_interval_minutes(state: SchedulerState) -> int:
    """The configured interval, doubled for each cycle in a row that applied to nothing or failed."""
    longest = max(state.interval_minutes, MAX_IDLE_INTERVAL_MINUTES)
    return min(state.interval_minutes * 2 ** min(state.idle_cycles, 16), longest)


async def _run_one_cycle(state: SchedulerState) -> None:
    """Run a single apply cycle for ``state.platform``. Its cycles never overlap
    (``apply_lock``), and it waits for a free slot so only so many platforms
    apply at once."""
    from .cli import _run

    if state.is_running:
        logger.info("Scheduler: an apply cycle is already running — skipping this trigger.")
        return

    assert state.apply_lock is not None
    state.is_running = True
    state.last_started_at = _now_iso()
    state.last_error = None
    applied: int | None = None
    started = asyncio.get_event_loop().time()
    logger.info("Scheduler: starting apply cycle (platform=%s)", state.platform)
    try:
        async with state.apply_lock, state.slots or contextlib.nullcontext():
            applied = await _run(state.config_path, state.platform, state.verbose)
    except asyncio.CancelledError:
        raise
    except SystemExit as exc:
        state.error_count += 1
        state.last_error = f"aborted (prerequisite/exit): {exc}"
        logger.error("Scheduler: apply cycle aborted: %s", exc)
    except Exception as exc:
        state.error_count += 1
        state.last_error = f"{type(exc).__name__}: {exc}"
        logger.exception("Scheduler: apply cycle failed")
    finally:
        from .chrome_profile import chrome_lock_was_detected

        state.chrome_lock_pending = chrome_lock_was_detected()
        # Back off while a platform applies to nothing or keeps failing. A cycle
        # lost to an open Chrome window retries quickly instead (see below).
        state.idle_cycles = 0 if applied or state.chrome_lock_pending else state.idle_cycles + 1
        state.run_count += 1
        state.last_finished_at = _now_iso()
        state.last_duration_seconds = round(asyncio.get_event_loop().time() - started, 1)
        state.is_running = False
        logger.info(
            "Scheduler: %s cycle finished in %ss (run #%d, errors=%d)",
            state.platform,
            state.last_duration_seconds,
            state.run_count,
            state.error_count,
        )
        if state.idle_cycles:
            logger.info(
                "Scheduler: %s applied nothing in %d cycle(s) in a row — next run in %d min.",
                state.platform,
                state.idle_cycles,
                next_interval_minutes(state),
            )


# How often to check whether Chrome has been closed when a cycle was skipped
# because the Chrome profile was locked.
CHROME_RETRY_POLL_SECONDS = 20

# Gap between platform loops' first cycles at startup.
STAGGER_SECONDS = 15


async def _wait_for_next_run(state: SchedulerState, interval_seconds: int) -> None:
    """Sleep until the next scheduled cycle.

    Normally this just waits the full ``interval_seconds``. But if the previous
    cycle was wasted because Chrome's profile was locked (Chrome still open), poll
    frequently and return as soon as Chrome is closed so we can retry right away
    instead of waiting out the whole interval. The interval still acts as an upper
    bound so we never wait longer than a normal cycle gap.
    """
    if not state.chrome_lock_pending:
        state.next_run_at = (datetime.now(timezone.utc) + timedelta(seconds=interval_seconds)).isoformat()
        await asyncio.sleep(interval_seconds)
        return

    from .chrome_profile import is_chrome_process_running

    logger.info(
        "Scheduler: last cycle was skipped because Chrome was open — will retry as soon "
        "as Chrome is closed (checking every %ds, up to %ds).",
        CHROME_RETRY_POLL_SECONDS,
        interval_seconds,
    )
    poll = min(CHROME_RETRY_POLL_SECONDS, interval_seconds)
    state.next_run_at = (datetime.now(timezone.utc) + timedelta(seconds=poll)).isoformat()
    waited = 0
    while waited < interval_seconds:
        await asyncio.sleep(poll)
        waited += poll
        if not is_chrome_process_running():
            logger.info("Scheduler: Chrome is now closed — retrying apply cycle.")
            return
    logger.info(
        "Scheduler: Chrome still open after %ds — running the scheduled cycle anyway.",
        interval_seconds,
    )


async def _scheduler_loop(state: SchedulerState, start_delay: float = 0) -> None:
    # staggered starts so the browsers don't all launch in the same second
    await asyncio.sleep(start_delay)
    if state.run_on_start:
        await _run_one_cycle(state)
    while True:
        try:
            await _wait_for_next_run(state, max(60, next_interval_minutes(state) * 60))
        except asyncio.CancelledError:
            break
        await _run_one_cycle(state)


# How long Ctrl+C may spend closing browsers before the process is ended anyway.
SHUTDOWN_DEADLINE_SECONDS = 10


def _exit_after(seconds: float) -> None:
    """End the process if it is still alive after ``seconds``.

    Worker threads (the ATS board reads) cannot be cancelled, and Python waits
    for them before exiting, which leaves Ctrl+C looking dead for minutes.
    """
    timer = threading.Timer(seconds, os._exit, args=(0,))
    timer.daemon = True
    timer.start()


def create_app_from_env() -> FastAPI:
    config_path = Path(os.environ["JAA_CONFIG_PATH"])
    platform = os.environ["JAA_PLATFORM"]
    interval_minutes = int(os.environ["JAA_INTERVAL_MINUTES"])
    verbose = os.environ["JAA_VERBOSE"] == "1"
    run_on_start = os.environ["JAA_RUN_ON_START"] == "1"
    return create_app(
        config_path=config_path,
        platform=platform,
        interval_minutes=interval_minutes,
        verbose=verbose,
        run_on_start=run_on_start,
        exit_deadline=SHUTDOWN_DEADLINE_SECONDS,
    )


def _platforms_to_schedule(config, platform: str) -> list[str]:
    """One loop per platform: 'all' and 'cookie' expand to the enabled platforms that can run unattended."""
    if platform not in ("all", "cookie"):
        return [platform]
    from .cli import unattended_platforms

    runnable, need_login = unattended_platforms(config, platform)
    if need_login:
        logger.warning(
            "Not scheduling %s: no saved login. Sign in once with: python main.py login --platform <name>",
            ", ".join(need_login),
        )
    return runnable


def create_app(
    *,
    config_path: Path,
    platform: str = "all",
    interval_minutes: int = 30,
    verbose: bool = False,
    run_on_start: bool = True,
    exit_deadline: float | None = None,
) -> FastAPI:
    states: list[SchedulerState] = []
    extra_tasks: list[asyncio.Task] = []
    stop_event: asyncio.Event | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal stop_event
        from .config import load_config

        config = load_config(Path(config_path))
        slots = asyncio.Semaphore(max(1, config.application.max_parallel_platforms))
        stop_event = asyncio.Event()
        for index, name in enumerate(_platforms_to_schedule(config, platform)):
            state = SchedulerState(
                config_path=Path(config_path),
                platform=name,
                interval_minutes=interval_minutes,
                verbose=verbose,
                run_on_start=run_on_start,
            )
            state.apply_lock = asyncio.Lock()
            state.slots = slots
            state.stop_event = stop_event
            state.loop_task = asyncio.create_task(_scheduler_loop(state, start_delay=index * STAGGER_SECONDS))
            states.append(state)

        from .cli import (
            _active_messenger,
            _messenger_listen,
            _messenger_mode,
            set_server_listener_channel,
        )

        channel = _active_messenger(config)
        if channel and _messenger_mode(config, channel) == "listener":
            for state in states:
                state.listener_active = True
            set_server_listener_channel(channel)
            # Re-applies from answered questions take a browser slot like any cycle.
            extra_tasks.append(
                asyncio.create_task(_messenger_listen(config, channel=channel, apply_lock=slots, stop_event=stop_event))
            )
            logger.info("%s listener started: will ask + apply replies until done.", channel)
        elif channel:
            logger.info(
                "%s mode=%s (not 'listener') — questions handled inline per cycle; no continuous listener.",
                channel,
                _messenger_mode(config, channel),
            )

        logger.info(
            "Jobs auto-apply server up: %s, every %d min each, up to %d at once (run_on_start=%s)",
            ", ".join(s.platform for s in states) or "no platforms",
            interval_minutes,
            config.application.max_parallel_platforms,
            run_on_start,
        )
        try:
            yield
        finally:
            if exit_deadline is not None:
                logger.info("Stopping — forced exit in %ss if work is still running.", exit_deadline)
                _exit_after(exit_deadline)
            set_server_listener_channel(None)
            stop_event.set()
            tasks = [t for s in states for t in (s.loop_task, s.one_off_run_task) if t] + extra_tasks
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            logger.info("Jobs auto-apply server stopped.")

    app = FastAPI(title="Jobs Auto-Apply Scheduler", lifespan=lifespan)
    app.state.schedulers = states

    @app.get("/")
    @app.get("/status")
    def status() -> dict:
        return {"platforms": {s.platform: s.snapshot() for s in states}}

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/run-now")
    async def run_now() -> JSONResponse:
        idle = [s for s in states if not s.is_running]
        if not idle:
            return JSONResponse(
                status_code=409,
                content={"started": [], "reason": "every platform is already running a cycle"},
            )
        for state in idle:
            state.one_off_run_task = asyncio.create_task(_run_one_cycle(state))
        return JSONResponse(content={"started": [s.platform for s in idle], "at": _now_iso()})

    return app
