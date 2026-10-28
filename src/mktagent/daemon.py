"""`mktagent daemon`: a long-running process that runs the agent every day at `schedule.daily_time`
(in `timezone`). Used in Docker and on any VM without a system scheduler. Each run is a fresh,
independent unit of work; a failed run is logged (and emailed) and the daemon simply waits for the next day.
Stops cleanly on Ctrl+C / SIGTERM (docker stop)."""
from __future__ import annotations

import logging
import re
import signal
import threading
from datetime import datetime, time, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

log = logging.getLogger("mktagent.daemon")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def next_run(now: datetime, hhmm: str) -> datetime:
    """The next occurrence of hhmm strictly after `now` (now is timezone-aware)."""
    m = _HHMM.match(hhmm or "")
    if not m:
        raise ValueError(f"schedule.daily_time must look like 02:00 (got '{hhmm}')")
    at = datetime.combine(now.date(), time(int(m[1]), int(m[2])), now.tzinfo)
    return at if at > now else datetime.combine(now.date() + timedelta(days=1), at.timetz())


def run_forever(job: Callable[[], None], daily_time: Callable[[], str], tz: str,
                stop: threading.Event | None = None, run_now: bool = False) -> None:
    stop = stop or threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: stop.set())
        except ValueError:  # not in the main thread (tests)
            pass
    if run_now:
        _safe(job)
    while not stop.is_set():
        when = next_run(datetime.now(ZoneInfo(tz)), daily_time())
        log.info("next run at %s", when.isoformat(timespec="minutes"))
        # Wake up at least every 5 minutes so a changed daily_time or a clock change is picked up.
        while not stop.is_set():
            left = (when - datetime.now(ZoneInfo(tz))).total_seconds()
            if left <= 0:
                break
            stop.wait(min(left, 300))
            now = datetime.now(ZoneInfo(tz))
            if now < when:  # still waiting: follow a changed daily_time
                when = next_run(now, daily_time())
        if not stop.is_set():
            _safe(job)
    log.info("daemon stopped")


def _safe(job: Callable[[], None]) -> None:
    try:
        job()
    except SystemExit as e:
        if e.code:
            log.error("run finished with exit code %s", e.code)
    except Exception:  # noqa: BLE001 - one failed night must not stop the daemon
        log.exception("run failed")
