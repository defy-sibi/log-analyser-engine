"""Hourly: catch up on payments, delete expired reports and stray uploads."""
from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine

from app import repo

log = logging.getLogger("defy.cleanup")


STRAY_AFTER_S = 3600  # an upload in progress has a file but no report yet


def sweep_uploads(upload_dir: Path, engine: Engine, everything: bool = False) -> int:
    """Remove upload files whose job is no longer running (all of them at startup)."""
    if not upload_dir.exists():
        return 0
    removed = 0
    with engine.begin() as c:
        for f in upload_dir.glob("*.bin"):
            row = None if everything else repo.report_row(c, f.stem)
            try:
                stray = row is None and time.time() - f.stat().st_mtime > STRAY_AFTER_S
            except FileNotFoundError:
                continue  # its analysis just finished
            if everything or stray or (row and row.status not in repo.RUNNING):
                f.unlink(missing_ok=True)
                removed += 1
    return removed


def run_once(upload_dir: Path, engine: Engine) -> tuple[int, int]:
    with engine.begin() as c:
        reports = repo.delete_expired(c, repo.now())
    files = sweep_uploads(upload_dir, engine)
    return reports, files


LOW_DISK_GB, LOW_DISK_SHARE = 1.0, 0.05


def check_disk(path: Path) -> None:
    """An incident when the data disk is nearly full (uploads and SQLite would start failing)."""
    usage = shutil.disk_usage(path)
    free_gb = usage.free / 1e9
    if free_gb < LOW_DISK_GB or usage.free / usage.total < LOW_DISK_SHARE:
        log.error("disk space low", extra={"free_gb": round(free_gb, 2),
                                           "free_pct": round(100 * usage.free / usage.total, 1)})


async def loop(upload_dir: Path, engine: Engine, settle_payments: Callable[[], None] | None = None,
               every_s: float = 3600) -> None:
    while True:
        if settle_payments:
            try:
                await asyncio.to_thread(settle_payments)
            except Exception:  # noqa: BLE001
                log.exception("payment check failed")
        try:
            reports, files = await asyncio.to_thread(run_once, upload_dir, engine)
            if reports or files:
                log.info("cleanup", extra={"reports_deleted": reports, "files_deleted": files})
            check_disk(upload_dir)
        except Exception:  # noqa: BLE001
            log.exception("cleanup failed")
        await asyncio.sleep(every_s)
