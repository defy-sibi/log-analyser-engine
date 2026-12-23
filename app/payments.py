"""Pay to unlock one report, with whichever provider is configured (app/razorpay.py or app/paypal.py).

The provider is asked where a payment stands when the buyer comes back, whenever a locked report is opened, before a
new payment starts, and hourly. So a buyer who pays and closes the tab still gets their report. No database
transaction is held open while waiting for the provider.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import Engine

from app import repo
from app.config import Settings
from app.gateway import PaymentError
from app.paypal import PayPal
from app.razorpay import Razorpay

log = logging.getLogger("defy.payments")
Provider = Razorpay | PayPal
KEEP_WHILE_PAYING = timedelta(days=1)


def provider(s: Settings) -> Provider | None:
    if s.razorpay_key_id:
        return Razorpay(s.razorpay_key_id, s.razorpay_key_secret)
    if s.paypal_client_id:
        return PayPal(s.paypal_env, s.paypal_client_id, s.paypal_client_secret)
    return None


def start(engine: Engine, s: Settings, p: Provider, report_id: str) -> tuple[str, str | None]:
    """("pay", payment page URL), or ("paid" | "pending", None) when an earlier payment already covers this report."""
    with engine.begin() as c:
        last = repo.latest_payment(c, report_id)
        # A report must not expire while someone is paying for it.
        repo.keep_report_until(c, report_id, repo.now() + KEEP_WHILE_PAYING)
    if last and last.status != "failed":
        outcome = settle(engine, s, p, report_id, last.order_id)
        if outcome in ("paid", "pending"):
            return outcome, None
        if outcome == "unpaid" and (p.reuse_for_s is None or
                                    last.created_at > repo.iso(repo.now() - timedelta(seconds=p.reuse_for_s))):
            return "pay", last.approve_url
    page = f"{s.public_base_url}/r/{report_id}"
    order_id, url = p.create(report_id, s.report_price, s.report_currency, f"{page}/paid", page)
    with engine.begin() as c:
        repo.add_payment(c, order_id, report_id, s.report_price, s.report_currency, url, repo.now())
    return "pay", url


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
