"""HTML pages. They are thin shells: the report page fetches everything from /api."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app import gst, payments, repo
from app.gateway import PaymentError
from engine import ENGINE_VERSION

log = logging.getLogger("defy.pages")
router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))


POLICIES = {"contact": "Contact us", "terms": "Terms of use", "privacy": "Privacy policy", "refunds": "Refund policy"}
POLICIES_UPDATED = "31 December 2026"  # change this whenever the wording of a policy changes


def seller(s) -> dict | None:
    """For the public pages. No GSTIN: a sole proprietor's contains their PAN, so it is only on invoices."""
    return {"name": s.seller_name, "address": s.seller_address, "email": s.seller_email,
            "phone": s.seller_phone, "state": gst.STATES[s.seller_gstin[:2]]} if s.seller_name else None


@router.get("/", response_class=HTMLResponse)
def landing(request: Request):
    s = request.app.state.settings
    return templates.TemplateResponse(request, "landing.html", {
        "max_mb": s.max_upload_mb, "ttl_days": s.result_ttl_days,
        "has_sample": bool(s.sample_report_id), "price": s.price_label if s.paywall else "", "seller": seller(s), "dji": s.dji, "version": ENGINE_VERSION})


@router.get("/r/{report_id}", response_class=HTMLResponse)
def report_page(request: Request, report_id: str):
    s = request.app.state.settings
    resp = templates.TemplateResponse(request, "report.html", {
        "report_id": report_id, "version": ENGINE_VERSION, "seller": seller(s), "map_tiles": s.map_tile_url,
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


def policy_page(page: str):
    def show(request: Request):
        s = request.app.state.settings
        if not s.seller_name:
            return HTMLResponse("This page isn't available yet.", status_code=404)
        return templates.TemplateResponse(request, "policy.html", {
            "page": page, "title": POLICIES[page], "updated": "" if page == "contact" else POLICIES_UPDATED,
            "seller": seller(s), "price": s.price_label if s.paywall else "", "ttl_days": s.result_ttl_days, "dji": s.dji,
            "map_host": urlsplit(s.map_tile_url).netloc, "version": ENGINE_VERSION})
    return show


for _page in POLICIES:
    router.add_api_route(f"/{_page}", policy_page(_page), response_class=HTMLResponse, methods=["GET"])


def document_view(d) -> dict:
    """What the page and the PDF both show, for one invoice or credit note."""
    b, credit = json.loads(d.body_json), d.kind == "credit_note"
    who, sold_by = b["buyer"], b["seller"]
    number = gst.number(d.kind, d.fy, d.seq)
    facts = [
        ("Credit note number" if credit else "Invoice number", number), ("Date", b["date"]),
        *([("Against invoice", f"{b['against']}, {b['against_date']}")] if credit else []),
        ("Sold by", sold_by["name"]), ("Address", sold_by["address"]), ("GSTIN", sold_by["gstin"]),
        ("Contact", ", ".join(filter(None, (sold_by["email"], sold_by["phone"])))),
        ("Billed to", who["name"] or "Consumer (not registered for GST)"),
        *([("Billing address", who["address"])] if who["address"] else []),
        *([("Buyer's GSTIN", who["gstin"])] if who["gstin"] else []),
        ("Place of supply", b["place_of_supply"]), ("Payment ID", b["payment_id"] or "-"),
        *([("Refund ID", b["refund_id"])] if credit else [])]
    lines = [(f"{b['item']}, SAC {b['sac']}, quantity 1", b["taxable"]),
             *((f"{t['name']} {t['rate']}%", t["amount"]) for t in b["taxes"]),
             ("Total refunded" if credit else "Total paid", b["total"])]
    return {"title": "Credit note" if credit else "Tax invoice", "number": number, "facts": facts, "lines": lines,
            "note": "Reverse charge: no. This is a computer-generated document."}


@router.get("/invoice/{token}", response_class=HTMLResponse)
def invoice(request: Request, token: str):
    s = request.app.state.settings
    with request.app.state.engine.begin() as c:
        pay = repo.payment_by_token(c, token)
        docs = [document_view(d) for d in repo.tax_documents(c, pay.order_id)] if pay else []
    if not docs:
        return HTMLResponse("This invoice doesn't exist, or the payment hasn't been confirmed yet.", status_code=404,
                            headers={"Cache-Control": "no-store"})
    return templates.TemplateResponse(request, "invoice.html", {
        "docs": docs, "seller": seller(s), "version": ENGINE_VERSION},
        headers={"X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@router.get("/sample")
def sample(request: Request):
    rid = request.app.state.settings.sample_report_id
    return RedirectResponse(f"/r/{rid}" if rid else "/", status_code=302)
