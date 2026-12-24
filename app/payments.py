"""Pay to unlock one report, with whichever provider is configured (app/razorpay.py or app/paypal.py).

The provider is asked where a payment stands when the buyer comes back, whenever a locked report is opened, before a
new payment starts, and hourly. So a buyer who pays and closes the tab still gets their report. No database
transaction is held open while waiting for the provider.
"""
from __future__ import annotations

import json
import logging
import secrets
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import Connection, Engine

from app import gst, repo
from app.config import Settings
from app.gateway import PaymentError
from app.paypal import PayPal
from app.razorpay import Razorpay

log = logging.getLogger("defy.payments")
Provider = Razorpay | PayPal
KEEP_WHILE_PAYING = timedelta(days=1)
REFUND_LOOKBACK = timedelta(days=30)  # a refund can take days to complete, and the server may have been down


def provider(s: Settings) -> Provider | None:
    if s.razorpay_key_id:
        return Razorpay(s.razorpay_key_id, s.razorpay_key_secret)
    if s.paypal_client_id:
        return PayPal(s.paypal_env, s.paypal_client_id, s.paypal_client_secret)
    return None


def start(engine: Engine, s: Settings, p: Provider, report_id: str,
          buyer: gst.Buyer | None = None) -> tuple[str, str | None, str | None]:
    """("pay", payment page URL, invoice token), or ("paid" | "pending", None, None) when an earlier payment already
    covers this report. The token opens the GST invoice once the payment is made."""
    token = secrets.token_urlsafe(24) if buyer else None
    with engine.begin() as c:
        last = repo.latest_payment(c, report_id)
        # A report must not expire while someone is paying for it.
        repo.keep_report_until(c, report_id, repo.now() + KEEP_WHILE_PAYING)
    if last and last.status != "failed":
        outcome = settle(engine, s, p, report_id, last.order_id)
        if outcome in ("paid", "pending"):
            return outcome, None, None
        if outcome == "unpaid" and (p.reuse_for_s is None or
                                    last.created_at > repo.iso(repo.now() - timedelta(seconds=p.reuse_for_s))):
            if buyer:  # the same payment page, with the details given this time
                with engine.begin() as c:
                    repo.set_buyer(c, last.order_id, asdict(buyer), token, s.gst_rate)
            return "pay", last.approve_url, token
    page = f"{s.public_base_url}/r/{report_id}"
    order_id, url = p.create(report_id, s.report_total, s.report_currency, f"{page}/paid", page)
    with engine.begin() as c:
        repo.add_payment(c, order_id, report_id, s.report_total, s.report_currency, url, repo.now())
        if buyer:
            repo.set_buyer(c, order_id, asdict(buyer), token, s.gst_rate)
    return "pay", url, token


def settle(engine: Engine, s: Settings, p: Provider, report_id: str, order_id: str, confirmed: bool = False) -> str:
    """Bring one order up to date and unlock its report if it was paid. Safe to repeat.

    `confirmed`: the provider vouched for the payment on the buyer's return, even if its records lag behind.
    Returns paid, pending, declined or unpaid."""
    with engine.begin() as c:
        pay = repo.get_payment(c, report_id, order_id)
        report = repo.get_status(c, report_id)
    if pay is None or report is None:
        return "unpaid"
    if pay.status == "paid" or not report.locked:
        return "paid"  # never take a second payment for an open report
    if pay.status == "failed":
        return "declined"

    r = p.check(order_id)
    if r.state == "paid" and (r.currency, r.amount) == (pay.currency, Decimal(pay.amount)):
        with engine.begin() as c:
            repo.unlock_report(c, report_id, order_id, r.payment_id, repo.now(), s.result_ttl_days)
            issue_invoice(c, s, report_id, order_id, r.payment_id)
        log.info("report paid for", extra={"order": order_id, "payment": r.payment_id})
        return "paid"
    if r.state == "paid":
        log.error("paid amount differs from the order", extra={"order": order_id, "payment": r.payment_id})
    if r.state == "unpaid" and not confirmed and pay.status == "created":
        return "unpaid"
    status = "failed" if r.state == "declined" else "pending"  # pending: don't invite a second payment
    with engine.begin() as c:
        repo.set_payment(c, order_id, status, r.payment_id, repo.now())
    return "declined" if status == "failed" else "pending"


def issue_invoice(c: Connection, s: Settings, report_id: str, order_id: str, payment_id: str | None) -> None:
    pay, at = repo.get_payment(c, report_id, order_id), repo.now()
    if not pay.buyer_json:
        return
    buyer = json.loads(pay.buyer_json)
    body = {
        "date": gst.date_label(at), "payment_id": payment_id, "sac": s.gst_sac, "item": "Flight log analysis report (online)",
        "seller": {"name": s.seller_name, "address": s.seller_address, "gstin": s.seller_gstin,
                   "email": s.seller_email, "phone": s.seller_phone},
        "buyer": buyer, "place_of_supply": f"{gst.STATES[buyer['state']]} ({buyer['state']})",
        **gst.tax_lines(Decimal(pay.amount), pay.gst_rate, s.seller_gstin[:2], buyer["state"])}
    repo.add_tax_document(c, "invoice", gst.financial_year(at), order_id, order_id, body, at)


def record_refunds(engine: Engine, p: Provider, now: datetime | None = None) -> None:
    """Hourly: refunds are made in Razorpay's dashboard. Each one needs a GST credit note against its invoice."""
    if not isinstance(p, Razorpay):
        return
    try:
        refunds = p.refunds((now or repo.now()) - REFUND_LOOKBACK)
    except PaymentError:
        log.exception("couldn't check for refunds")
        return  # the next hour looks back over the same days
    for r in refunds:
        with engine.begin() as c:
            pay = repo.payment_by_capture(c, r.payment_id)
            invoice = next((d for d in repo.tax_documents(c, pay.order_id) if d.kind == "invoice"), None) if pay else None
            if not invoice:
                continue  # not one of ours, or sold before invoices existed
            at, original = repo.now(), json.loads(invoice.body_json)
            body = {**original, "date": gst.date_label(at), "refund_id": r.refund_id,
                    "against": gst.number("invoice", invoice.fy, invoice.seq), "against_date": original["date"],
                    **gst.tax_lines(r.amount, pay.gst_rate, original["seller"]["gstin"][:2], original["buyer"]["state"])}
            if repo.add_tax_document(c, "credit_note", gst.financial_year(at), pay.order_id, r.refund_id, body, at):
                log.info("refund recorded", extra={"order": pay.order_id, "refund": r.refund_id})


def hourly(engine: Engine, s: Settings, p: Provider) -> None:
    settle_open(engine, s, p)
    record_refunds(engine, p)


def settle_open(engine: Engine, s: Settings, p: Provider) -> None:
    """Hourly: catch buyers who paid but never came back to the report."""
    with engine.begin() as c:
        rows = repo.open_payments(c)
    for row in rows:
        try:
            settle(engine, s, p, row.report_id, row.order_id)
        except PaymentError:
            log.exception("couldn't check a payment", extra={"order": row.order_id})
            return  # the provider is likely down: try them all again next hour
