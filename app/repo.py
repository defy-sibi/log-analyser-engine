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


def create_report(conn: Connection, report_id: str, file_name: str, file_size: int, at: datetime,
                  locked: bool = False) -> None:
    conn.execute(text(
        "INSERT INTO reports (id, status, progress, file_name, file_size, engine_version, created_at, locked) "
        "VALUES (:id, 'queued', 0, :fn, :fs, :ev, :at, :locked)"),
        {"locked": int(locked), "id": report_id, "fn": file_name[:255], "fs": file_size, "ev": ENGINE_VERSION, "at": iso(at)})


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
        "finished_at, expires_at, overall, locked FROM reports WHERE id = :id "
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


def add_payment(conn: Connection, order_id: str, report_id: str, amount: str, currency: str, approve_url: str,
                at: datetime) -> None:
    conn.execute(text(
        "INSERT INTO payments (order_id, report_id, status, amount, currency, approve_url, created_at, updated_at) "
        "VALUES (:o, :r, 'created', :a, :c, :u, :at, :at)"),
        {"o": order_id, "r": report_id, "a": amount, "c": currency, "u": approve_url, "at": iso(at)})


def get_payment(conn: Connection, report_id: str, order_id: str):
    return conn.execute(text("SELECT * FROM payments WHERE order_id = :o AND report_id = :r"),
                        {"o": order_id, "r": report_id}).first()


def latest_payment(conn: Connection, report_id: str):
    return conn.execute(text("SELECT * FROM payments WHERE report_id = :r ORDER BY created_at DESC, rowid DESC LIMIT 1"),
                        {"r": report_id}).first()


def set_payment(conn: Connection, order_id: str, status: str, capture_id: str | None, at: datetime) -> None:
    """A paid order stays paid, whatever a slower request finds."""
    conn.execute(text("UPDATE payments SET status = :s, capture_id = COALESCE(:cap, capture_id), updated_at = :at "
                      "WHERE order_id = :o AND status != 'paid'"),
                 {"s": status, "cap": capture_id, "at": iso(at), "o": order_id})


def open_payments(conn: Connection):
    return conn.execute(text(
        "SELECT p.order_id, p.report_id FROM payments p JOIN reports r ON r.id = p.report_id "
        "WHERE p.status IN ('created','pending') AND r.locked = 1 ORDER BY p.created_at DESC")).all()


def keep_report_until(conn: Connection, report_id: str, until: datetime) -> None:
    conn.execute(text("UPDATE reports SET expires_at = :u WHERE id = :id AND expires_at < :u"),
                 {"u": iso(until), "id": report_id})


def unlock_report(conn: Connection, report_id: str, order_id: str, capture_id: str | None, at: datetime, ttl_days: int) -> None:
    """Payment recorded and report opened together. The buyer gets the full retention time from now."""
    set_payment(conn, order_id, "paid", capture_id, at)
    conn.execute(text("UPDATE reports SET locked = 0, expires_at = :exp WHERE id = :id AND locked = 1"),
                 {"exp": iso(at + timedelta(days=ttl_days)), "id": report_id})


def set_buyer(conn: Connection, order_id: str, buyer: dict, invoice_token: str, gst_rate: str) -> None:
    conn.execute(text("UPDATE payments SET buyer_json = :b, invoice_token = :t, gst_rate = COALESCE(gst_rate, :g) "
                      "WHERE order_id = :o AND status = 'created'"),
                 {"b": json.dumps(buyer), "t": invoice_token, "g": gst_rate, "o": order_id})


def payment_by_order(conn: Connection, order_id: str):
    return conn.execute(text("SELECT * FROM payments WHERE order_id = :o"), {"o": order_id}).first()


def payment_by_token(conn: Connection, invoice_token: str):
    return conn.execute(text("SELECT * FROM payments WHERE invoice_token = :t"), {"t": invoice_token}).first()


def payment_by_capture(conn: Connection, capture_id: str):
    return conn.execute(text("SELECT * FROM payments WHERE capture_id = :c AND status = 'paid'"),
                        {"c": capture_id}).first()


def add_tax_document(conn: Connection, kind: str, fy: str, order_id: str, source_id: str, body: dict, at: datetime) -> bool:
    """Take the next number and record the document, in one statement. False if it was issued before."""
    return conn.execute(text(
        "INSERT INTO tax_documents (kind, fy, seq, order_id, source_id, body_json, issued_at) "
        "SELECT :k, :fy, COALESCE(MAX(seq), 0) + 1, :o, :src, :b, :at FROM tax_documents WHERE kind = :k AND fy = :fy "
        "ON CONFLICT (source_id) DO NOTHING"),
        {"k": kind, "fy": fy, "o": order_id, "src": source_id, "b": json.dumps(body), "at": iso(at)}).rowcount == 1


def tax_documents(conn: Connection, order_id: str | None = None):
    """Oldest first, for one order or all of them."""
    return conn.execute(text("SELECT * FROM tax_documents WHERE :o IS NULL OR order_id = :o ORDER BY issued_at, rowid"),
                        {"o": order_id}).all()


def report_row(conn: Connection, report_id: str):
    return conn.execute(text("SELECT * FROM reports WHERE id = :id"), {"id": report_id}).first()
