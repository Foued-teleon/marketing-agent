"""Reliability: a run lock (the nightly task and a manual run never overlap) and recovery of runs
interrupted by a crash or power loss. Safe to run repeatedly."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from .audit import audit
from .db import get_setting, now_iso, set_setting

RUN_LOCK_HOURS = 3


class RunLocked(RuntimeError):
    pass


def acquire_lock(conn: sqlite3.Connection, name: str, now: datetime | None = None) -> None:
    """Refuse to start `name` while another run holds the lock (stale locks expire after RUN_LOCK_HOURS)."""
    now = now or datetime.now(timezone.utc)
    key = f"lock:{name}"
    conn.execute("BEGIN IMMEDIATE")
    try:
        held = get_setting(conn, key)
        if held and now - datetime.fromisoformat(held) < timedelta(hours=RUN_LOCK_HOURS):
            raise RunLocked(f"a {name} run has been in progress since {held[:16]}")
        set_setting(conn, key, now.isoformat(timespec="seconds"))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def release_lock(conn: sqlite3.Connection, name: str) -> None:
    conn.execute("DELETE FROM settings WHERE key=?", (f"lock:{name}",))


def recover_interrupted_runs(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    """Runs left 'running' by a crash or power cut are closed as errors so health checks see them."""
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(hours=RUN_LOCK_HOURS)).isoformat()
    rows = conn.execute("SELECT id FROM runs WHERE status='running' AND started_at < ?", (cutoff,)).fetchall()
    for r in rows:
        conn.execute("UPDATE runs SET status='error', finished_at=?, error=? WHERE id=?",
                     (now_iso(), "interrupted (computer off or process killed); recovered", r["id"]))
        audit(conn, "system", "run.recovered", "run", r["id"])
    return len(rows)
