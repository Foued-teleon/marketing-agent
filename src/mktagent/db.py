"""SQLite access. One connection per unit of work; WAL so a manual run and the nightly task can coexist."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)  # autocommit
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(resources.files("mktagent").joinpath("schema.sql").read_text(encoding="utf-8"))
    _migrate(conn)
    return conn


SCHEMA_VERSION = 4  # v0.4: posts go to a spreadsheet (generated_posts); older tables are left untouched


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive column migrations for databases created by older versions."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(research_items)")}
    if "relevance" not in cols:
        conn.execute("ALTER TABLE research_items ADD COLUMN relevance REAL NOT NULL DEFAULT 0")
    if int(get_setting(conn, "schema_version", "1")) < SCHEMA_VERSION:
        set_setting(conn, "schema_version", str(SCHEMA_VERSION))


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
