"""Applies migrations/000N_*.sql above PRAGMA user_version, in order, each in a transaction."""
from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import Engine

MIGRATIONS = Path(__file__).with_name("migrations")


def migrate(engine: Engine) -> int:
    files = sorted(MIGRATIONS.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        current = cur.execute("PRAGMA user_version").fetchone()[0]
        applied = 0
        for f in files:
            n = int(re.match(r"(\d+)", f.name).group(1))
            if n <= current:
                continue
            cur.executescript(f"BEGIN;\n{f.read_text()}\nPRAGMA user_version = {n};\nCOMMIT;")
            applied += 1
        raw.commit()
        return applied
    finally:
        raw.close()
