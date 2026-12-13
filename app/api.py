"""JSON routes under /api."""
from __future__ import annotations

import logging
import secrets
from typing import Literal

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app import repo
from app.messages import message
from app.ratelimit import allow_upload, hash_ip
from app.uploads import UploadError, save_upload

log = logging.getLogger("defy.api")
router = APIRouter(prefix="/api")
REPORT_HEADERS = {"X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"}


def error(code: str, status: int, headers: dict | None = None, **kw) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message(code, **kw)}}, status_code=status,
                        headers={**REPORT_HEADERS, **(headers or {})})


def _engine(request: Request):
    return request.app.state.engine


@router.post("/reports", status_code=202)
async def upload(request: Request, file: UploadFile | None = File(default=None)):
    s = request.app.state.settings
    runner = request.app.state.runner
    ip_hash = hash_ip(request.client.host if request.client else "unknown", s.ip_hash_salt)
    with _engine(request).begin() as c:
        if not allow_upload(c, ip_hash, s.rate_limit_per_hour):
            return error("RATE_LIMITED", 429, {"Retry-After": "3600"})
    if not runner.can_accept():
        log.warning("queue full, upload turned away", extra={"queued": runner.queue.qsize()})
        return error("BUSY", 503, {"Retry-After": "30"})

    report_id = secrets.token_urlsafe(16)
    path = s.upload_dir / f"{report_id}.bin"
    try:
        size = await save_upload(file, path, s.max_upload_bytes)
    except UploadError as e:
        return error(e.code, e.status, max_mb=s.max_upload_mb)
    at = repo.now()
    with _engine(request).begin() as c:
        repo.record_upload(c, ip_hash, at)
        repo.create_report(c, report_id, file.filename, size, at)
    await runner.submit(runner.spec(report_id, path, repo.iso(at), size, file.filename or ""))
    return JSONResponse(
        {"report_id": report_id, "status_url": f"/api/reports/{report_id}/status",
         "report_url": f"/r/{report_id}"},
        status_code=202, headers=REPORT_HEADERS)


@router.get("/reports/{report_id}/status")
def status(request: Request, report_id: str):
    with _engine(request).begin() as c:
        row = repo.get_status(c, report_id)
    if row is None:
        return error("NOT_FOUND", 404)
    err = {"code": row.error_code, "message": row.error_message} if row.status == "failed" else None
    return JSONResponse({"status": row.status, "progress": row.progress, "error": err}, headers=REPORT_HEADERS)


@router.get("/reports/{report_id}")
def report(request: Request, report_id: str):
    with _engine(request).begin() as c:
        row = repo.get_status(c, report_id)
        if row is None:
            return error("NOT_FOUND", 404)
        if row.status != "done":
            return error("NOT_READY", 409)
        body = repo.get_body(c, report_id)
    body.update(report_id=report_id, file_name=row.file_name, created_at=row.created_at,
                expires_at=row.expires_at, feedback_enabled=request.app.state.settings.feedback_enabled)
    return JSONResponse(body, headers={**REPORT_HEADERS, "Cache-Control": "private, max-age=3600"})


@router.get("/reports/{report_id}/signals/{check_id}")
def signals(request: Request, report_id: str, check_id: str):
    with _engine(request).begin() as c:
        row = repo.get_status(c, report_id)
        if row is None:
            return error("NOT_FOUND", 404)
        if row.status != "done":
            return error("NOT_READY", 409)
        series = repo.get_signals(c, report_id, check_id)
    if series is None:
        return error("UNKNOWN_CHECK", 404)
    return JSONResponse(series, headers={**REPORT_HEADERS, "Cache-Control": "private, max-age=3600"})


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_id: str = Field(max_length=40)
    verdict: Literal["helpful", "wrong"]
    comment: str | None = Field(default=None, max_length=1000)
    email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@router.post("/reports/{report_id}/feedback", status_code=204)
def feedback(request: Request, report_id: str, fb: FeedbackIn):
    if not request.app.state.settings.feedback_enabled:
        return error("FEEDBACK_DISABLED", 404)
    with _engine(request).begin() as c:
        row = repo.get_status(c, report_id)
        body = repo.get_body(c, report_id) if row is not None and row.status == "done" else None
        if body is None:
            return error("NOT_FOUND", 404)
        check = next((x for x in body["checks"] if x["id"] == fb.check_id), None)
        if check is None:
            return error("UNKNOWN_CHECK", 404)
        repo.add_feedback(c, report_id, check, body.get("thresholds_version"), fb.verdict, fb.comment, fb.email,
                          repo.now())
    return Response(status_code=204, headers=REPORT_HEADERS)


@router.get("/health")
def health(request: Request):
    from engine import ENGINE_VERSION
    runner = request.app.state.runner
    return {"ok": True, "engine_version": ENGINE_VERSION, "jobs_running": runner.running,
            "jobs_waiting": runner.queue.qsize()}
