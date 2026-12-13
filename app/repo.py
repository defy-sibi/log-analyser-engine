"""All SQL lives here. Times are ISO 8601 UTC strings."""
from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import Connection, text

from engine import ENGINE_VERSION  # light: engine/__init__ imports nothing heavy at module level

if TYPE_CHECKING:  # keep pandas out of the job process until its memory limit is set
    from engine.models import Report

RUNNING = ("queued", "parsing", "analysing")


def now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def create_report(conn: Connection, report_id: str, file_name: str, file_size: int, at: datetime) -> None:
    conn.execute(text(
        "INSERT INTO reports (id, status, progress, file_name, file_size, engine_version, created_at) "
        "VALUES (:id, 'queued', 0, :fn, :fs, :ev, :at)"),
        {"id": report_id, "fn": file_name[:255], "fs": file_size, "ev": ENGINE_VERSION, "at": iso(at)})


def set_progress(conn: Connection, report_id: str, status: str, progress: int, at: datetime | None = None) -> None:
    conn.execute(text(
        "UPDATE reports SET status = :s, progress = :p, started_at = COALESCE(started_at, :at) "
        "WHERE id = :id AND status IN ('queued','parsing','analysing')"),
        {"s": status, "p": max(0, min(100, int(progress))), "id": report_id, "at": iso(at or now())})


def set_failed(conn: Connection, report_id: str, code: str, message: str, at: datetime, ttl_days: int) -> None:
    conn.execute(text(
        "UPDATE reports SET status = 'failed', progress = 100, error_code = :c, error_message = :m, "
        "finished_at = :at, expires_at = :exp WHERE id = :id"),
        {"c": code, "m": message, "at": iso(at), "exp": iso(at + timedelta(days=ttl_days)), "id": report_id})


def fail_if_running(conn: Connection, report_id: str, code: str, message: str, at: datetime, ttl_days: int) -> bool:
    row = conn.execute(text("SELECT status FROM reports WHERE id = :id"), {"id": report_id}).first()
    if row and row.status in RUNNING:
        set_failed(conn, report_id, code, message, at, ttl_days)
        return True
    return False


def clean(obj):
    """NaN/inf -> None, so a stored report is always valid JSON."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [clean(v) for v in obj]
    return obj


def save_result(conn: Connection, report_id: str, report: Report, at: datetime, ttl_days: int | None) -> None:
    """Body, signals and the done status in one transaction: readers never see half a report."""
    conn.execute(text("INSERT OR REPLACE INTO report_bodies (report_id, body_json) VALUES (:id, :b)"),
                 {"id": report_id, "b": json.dumps(clean(report.body()), allow_nan=False)})
    for check_id, series in report.signals.items():
        conn.execute(text("INSERT OR REPLACE INTO report_signals (report_id, check_id, series_json) "
                          "VALUES (:id, :c, :s)"),
                     {"id": report_id, "c": check_id, "s": json.dumps(clean(series), separators=(",", ":"), allow_nan=False)})
    conn.execute(text(
        "UPDATE reports SET status = 'done', progress = 100, overall = :o, vehicle = :v, firmware = :f, "
        "thresholds_version = :tv, finished_at = :at, expires_at = :exp WHERE id = :id"),
        {"o": report.overall.value, "v": report.summary.vehicle, "f": report.summary.firmware,
         "tv": report.thresholds_version, "at": iso(at),
         "exp": iso(at + timedelta(days=ttl_days)) if ttl_days else None, "id": report_id})


def get_status(conn: Connection, report_id: str, at: datetime | None = None):
    return conn.execute(text(
        "SELECT id, status, progress, error_code, error_message, file_name, file_size, created_at, "
        "finished_at, expires_at FROM reports WHERE id = :id "
        "AND (expires_at IS NULL OR expires_at > :now)"),
        {"id": report_id, "now": iso(at or now())}).first()


def get_body(conn: Connection, report_id: str) -> dict | None:
    row = conn.execute(text("SELECT body_json FROM report_bodies WHERE report_id = :id"), {"id": report_id}).first()
    return clean(json.loads(row.body_json)) if row else None  # clean: reports saved before the fix


def get_signals(conn: Connection, report_id: str, check_id: str) -> dict | None:
    row = conn.execute(text("SELECT series_json FROM report_signals WHERE report_id = :id AND check_id = :c"),
                       {"id": report_id, "c": check_id}).first()
    return clean(json.loads(row.series_json)) if row else None


def add_feedback(conn: Connection, report_id: str, check: dict, thresholds_version: str | None,
                 verdict: str, comment: str | None, email: str | None, at: datetime) -> None:
    conn.execute(text(
        "INSERT INTO feedback (report_id, check_id, check_status, check_finding, thresholds_version, verdict, "
        "comment, email, created_at) VALUES (:r, :c, :s, :f, :tv, :v, :cm, :e, :at)"),
        {"r": report_id, "c": check["id"], "s": check["status"], "f": check["finding"], "tv": thresholds_version,
         "v": verdict, "cm": comment, "e": email, "at": iso(at)})


def record_job_stats(conn: Connection, *, created_at: str, file_size: int, status: str, error_code: str | None,
                     seconds: float | None, vehicle: str | None = None, firmware: str | None = None,
                     check_statuses: dict | None = None) -> None:
    conn.execute(text(
        "INSERT INTO job_stats (created_at, file_size, status, error_code, seconds_to_report, vehicle, firmware, "
        "check_statuses) VALUES (:c, :fs, :s, :e, :sec, :v, :f, :cs)"),
        {"c": created_at, "fs": file_size, "s": status, "e": error_code, "sec": seconds, "v": vehicle,
         "f": firmware, "cs": json.dumps(check_statuses) if check_statuses else None})


def uploads_since(conn: Connection, ip_hash: str, since: datetime) -> int:
    return conn.execute(text("SELECT COUNT(*) FROM upload_events WHERE ip_hash = :h AND created_at > :s"),
                        {"h": ip_hash, "s": iso(since)}).scalar_one()


def record_upload(conn: Connection, ip_hash: str, at: datetime) -> None:
    conn.execute(text("INSERT INTO upload_events (ip_hash, created_at) VALUES (:h, :at)"),
                 {"h": ip_hash, "at": iso(at)})


def delete_expired(conn: Connection, at: datetime) -> int:
    n = conn.execute(text("DELETE FROM reports WHERE expires_at IS NOT NULL AND expires_at <= :now"),
                     {"now": iso(at)}).rowcount
    conn.execute(text("DELETE FROM upload_events WHERE created_at <= :cut"), {"cut": iso(at - timedelta(hours=24))})
    return n


def mark_interrupted(conn: Connection, message: str, at: datetime, ttl_days: int) -> int:
    return conn.execute(text(
        "UPDATE reports SET status = 'failed', progress = 100, error_code = 'INTERRUPTED', error_message = :m, "
        "finished_at = :at, expires_at = :exp WHERE status IN ('queued','parsing','analysing')"),
        {"m": message, "at": iso(at), "exp": iso(at + timedelta(days=ttl_days))}).rowcount


def report_row(conn: Connection, report_id: str):
    return conn.execute(text("SELECT * FROM reports WHERE id = :id"), {"id": report_id}).first()
