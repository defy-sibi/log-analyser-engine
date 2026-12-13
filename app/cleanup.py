"""Hourly: delete expired reports and stray uploads."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sqlalchemy import Engine

from app import repo

log = logging.getLogger("defy.cleanup")


def sweep_uploads(upload_dir: Path, engine: Engine, everything: bool = False) -> int:
    """Remove upload files whose job is no longer running (all of them at startup)."""
    if not upload_dir.exists():
        return 0
    removed = 0
    with engine.begin() as c:
        for f in upload_dir.glob("*.bin"):
            row = None if everything else repo.report_row(c, f.stem)
            if everything or row is None or row.status not in repo.RUNNING:
                f.unlink(missing_ok=True)
                removed += 1
    return removed


def run_once(upload_dir: Path, engine: Engine) -> tuple[int, int]:
    with engine.begin() as c:
        reports = repo.delete_expired(c, repo.now())
    files = sweep_uploads(upload_dir, engine)
    return reports, files


async def loop(upload_dir: Path, engine: Engine, every_s: float = 3600) -> None:
    while True:
        try:
            reports, files = await asyncio.to_thread(run_once, upload_dir, engine)
            if reports or files:
                log.info("cleanup", extra={"reports_deleted": reports, "files_deleted": files})
        except Exception:  # noqa: BLE001
            log.exception("cleanup failed")
        await asyncio.sleep(every_s)
