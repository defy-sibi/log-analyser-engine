"""Razorpay Payment Links: buyers pay by UPI, card or netbanking on Razorpay's own page.

Razorpay takes the money there and then, before the buyer comes back to us. So a payment is confirmed by asking
Razorpay about the link, never by trusting the return address.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal

from app.gateway import PaymentError, Refund, Result, send

HOST = "https://api.razorpay.com"
LINK_LIFETIME_S = 30 * 60  # Razorpay's minimum is 15 minutes


class Razorpay:
    name = "Razorpay"
    methods = "UPI, card or netbanking"
    reuse_for_s = None  # reuse the open link until Razorpay says it expired, so only one can ever be paid

    def __init__(self, key_id: str, key_secret: str):
        self._secret = key_secret.encode()
        self._headers = {"Authorization": "Basic " + base64.b64encode(f"{key_id}:{key_secret}".encode()).decode(),
                         "Content-Type": "application/json"}

    def create(self, report_id: str, amount: str, currency: str, return_url: str, cancel_url: str) -> tuple[str, str]:
        link = self._call("POST", "/v1/payment_links", {
            "amount": int(Decimal(amount) * 100), "currency": currency, "accept_partial": False,
            "description": "Defy flight log report", "reference_id": f"{report_id}-{secrets.token_hex(4)}",
            "expire_by": int(time.time()) + LINK_LIFETIME_S, "reminder_enable": False,
            "notify": {"sms": False, "email": False}, "callback_url": return_url, "callback_method": "get"})
        return link["id"], link["short_url"]

    def returned(self, params: Mapping[str, str]) -> tuple[str, bool]:
        """(link id, whether Razorpay's signature proves a payment was made)."""
        link_id = params.get("razorpay_payment_link_id", "")
        signed = "|".join([link_id, *(params.get(f"razorpay_{k}", "") for k in (
            "payment_link_reference_id", "payment_link_status", "payment_id"))])
        expected = hmac.new(self._secret, signed.encode(), hashlib.sha256).hexdigest()
        ok = hmac.compare_digest(expected.encode(), params.get("razorpay_signature", "").encode())
        return link_id, ok and params.get("razorpay_payment_link_status") == "paid"

    def check(self, order_id: str) -> Result:
        try:
            link = self._call("GET", f"/v1/payment_links/{order_id}")
        except PaymentError as e:
            if e.status in (400, 404):  # no such link for these keys, e.g. after switching from test to live
                return Result("declined")
            raise
        if link["status"] == "created":
            return Result("unpaid")
        if link["status"] in ("expired", "cancelled"):
            return Result("declined")
        payment = (link.get("payments") or [{}])[-1]
        return Result("paid" if link["status"] == "paid" else "pending", payment.get("payment_id"),
                      Decimal(link["amount_paid"]) / 100, link["currency"])

    def refunds(self, since: datetime) -> list[Refund]:
        """Every completed refund on the account, including any for other things sold through it."""
        found, skip = [], 0
        while True:
            page = self._call("GET", f"/v1/refunds?from={int(since.timestamp())}&count=100&skip={skip}")["items"]
            found += [Refund(r["id"], r["payment_id"], Decimal(r["amount"]) / 100, datetime.fromtimestamp(r["created_at"], UTC))
                      for r in page if r["status"] == "processed"]
            if len(page) < 100:
                return sorted(found, key=lambda r: r.at)
            skip += 100

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        return send(method, HOST + path, None if body is None else json.dumps(body).encode(), self._headers)
