"""Append-only audit log. The table has triggers that reject UPDATE and DELETE."""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from .config import redact
from .db import now_iso

log = logging.getLogger("mktagent.audit")


def audit(conn: sqlite3.Connection, actor: str, action: str, entity: str = "",
          entity_id: Any = "", **details: Any) -> None:
    payload = redact(json.dumps(details, default=str, ensure_ascii=False))
    conn.execute(
        "INSERT INTO audit_log(ts, actor, action, entity, entity_id, details_json) VALUES(?,?,?,?,?,?)",
        (now_iso(), actor, action, entity, str(entity_id), payload),
    )
    log.info("%s %s %s#%s %s", actor, action, entity, entity_id, payload[:200])
