"""Nightly backups: a consistent SQLite snapshot (online backup API, safe while another run is open)
plus a copy of the YAML config. Keeps the newest `keep` backups."""
from __future__ import annotations

import logging
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from .config import Settings

log = logging.getLogger("mktagent.backup")


def backup(s: Settings, keep: int = 14, config_dir: Path = Path("config")) -> Path:
    root = s.data_dir / "backups"
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    dest = root / stamp
    dest.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(s.db_path))
    out = sqlite3.connect(str(dest / "agent.db"))
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    for f in ("config.yaml", "brand.yaml"):
        if (config_dir / f).exists():
            shutil.copy2(config_dir / f, dest / f)
    for old in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True)[keep:]:
        shutil.rmtree(old, ignore_errors=True)
    log.info("backup written to %s", dest)
    return dest
