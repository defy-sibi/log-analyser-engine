"""HTML pages. They are thin shells: the report page fetches everything from /api."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app import payments
from app.gateway import PaymentError
from engine import ENGINE_VERSION

log = logging.getLogger("defy.pages")
router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))


@router.get("/", response_class=HTMLResponse)
def landing(request: Request):
    s = request.app.state.settings
    return templates.TemplateResponse(request, "landing.html", {
        "max_mb": s.max_upload_mb, "ttl_days": s.result_ttl_days,
        "has_sample": bool(s.sample_report_id), "price": s.price_label if s.paywall else "", "version": ENGINE_VERSION})


@router.get("/r/{report_id}", response_class=HTMLResponse)
def report_page(request: Request, report_id: str):
    s = request.app.state.settings
    resp = templates.TemplateResponse(request, "report.html", {
        "report_id": report_id, "version": ENGINE_VERSION, "map_tiles": s.map_tile_url,
        "map_attribution": s.map_attribution, "map_max_zoom": s.map_max_zoom})
    resp.headers["X-Robots-Tag"] = "noindex"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@router.get("/r/{report_id}/paid")
def payment_return(request: Request, report_id: str):
    """The payment provider sends the buyer back here."""
    s, provider, outcome = request.app.state.settings, request.app.state.provider, "unpaid"
    if provider:
        order_id, confirmed = provider.returned(request.query_params)
        try:
            outcome = payments.settle(request.app.state.engine, s, provider, report_id, order_id, confirmed)
        except PaymentError:
            log.exception("couldn't complete a payment")
            outcome = "unknown"
    query = "" if outcome == "paid" else f"?payment={outcome}"
    return RedirectResponse(f"/r/{report_id}{query}", status_code=303,
                            headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@router.get("/sample")
def sample(request: Request):
    rid = request.app.state.settings.sample_report_id
    return RedirectResponse(f"/r/{rid}" if rid else "/", status_code=302)
