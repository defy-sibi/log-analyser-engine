"""PayPal Orders v2, for buyers outside India. PayPal charges only when we capture an order the buyer approved."""
from __future__ import annotations

import base64
import json
import logging
import secrets
import threading
import time
from collections.abc import Mapping
from decimal import Decimal

from app.gateway import PaymentError, Result, send

log = logging.getLogger("defy.payments")
HOSTS = {"sandbox": "https://api-m.sandbox.paypal.com", "live": "https://api-m.paypal.com"}


class PayPal:
    name = "PayPal"
    methods = "PayPal or card"
    reuse_for_s = 2 * 3600  # an unapproved order lapses after about 3 hours

    def __init__(self, env: str, client_id: str, secret: str):
        self.host = HOSTS[env]
        self._basic = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
        self._token, self._token_until = "", 0.0
        self._lock = threading.Lock()

    def create(self, report_id: str, amount: str, currency: str, return_url: str, cancel_url: str) -> tuple[str, str]:
        order = self._call("POST", "/v2/checkout/orders", {
            "intent": "CAPTURE",
            "purchase_units": [{"custom_id": report_id, "description": "Defy flight log report",
                                "amount": {"currency_code": currency, "value": amount}}],
            "payment_source": {"paypal": {"experience_context": {
                "brand_name": "Defy", "user_action": "PAY_NOW", "shipping_preference": "NO_SHIPPING",
                "return_url": return_url, "cancel_url": cancel_url}}},
        }, secrets.token_urlsafe(16))
        url = next((x["href"] for x in order.get("links", []) if x.get("rel") in ("payer-action", "approve")), None)
        if not url:
            raise PaymentError("NO_APPROVAL_LINK")
        return order["id"], url

    def returned(self, params: Mapping[str, str]) -> tuple[str, bool]:
        return params.get("token", ""), False

    def check(self, order_id: str) -> Result:
        path = f"/v2/checkout/orders/{order_id}"
        try:
            order = self._call("GET", path)
        except PaymentError as e:
            if e.status in (400, 404, 422):  # lapsed, or not one of ours
                return Result("declined")
            raise
        if order.get("status") == "APPROVED":
            try:
                # The same request id every time: a retry returns the first capture instead of charging again.
                order = self._call("POST", f"{path}/capture", {}, f"capture-{order_id}")
            except PaymentError as e:
                if e.issue == "ORDER_ALREADY_CAPTURED":
                    order = self._call("GET", path)
                elif e.status == 422:  # refused outright, so nothing was charged
                    if e.issue != "INSTRUMENT_DECLINED":  # not the buyer's card: likely our account or settings
                        log.error("PayPal refused a capture", extra={"order": order_id, "issue": e.issue})
                    return Result("declined")
                else:
                    raise
        captures = ((order.get("purchase_units") or [{}])[0].get("payments") or {}).get("captures") or []
        if not captures:
            return Result("unpaid")
        cap = captures[-1]
        state = {"COMPLETED": "paid", "PENDING": "pending"}.get(cap["status"], "declined")
        return Result(state, cap["id"], Decimal(cap["amount"]["value"]), cap["amount"]["currency_code"])

    def _access_token(self) -> str:
        with self._lock:
            if time.monotonic() >= self._token_until:
                r = send("POST", f"{self.host}/v1/oauth2/token", b"grant_type=client_credentials", {
                    "Authorization": f"Basic {self._basic}", "Content-Type": "application/x-www-form-urlencoded"})
                self._token = r["access_token"]
                self._token_until = time.monotonic() + max(0, int(r.get("expires_in", 0)) - 60)
            return self._token

    def _call(self, method: str, path: str, body: dict | None = None, request_id: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._access_token()}", "Content-Type": "application/json",
                   "Prefer": "return=representation"}
        if request_id:
            headers["PayPal-Request-Id"] = request_id
        try:
            return send(method, self.host + path, None if body is None else json.dumps(body).encode(), headers)
        except PaymentError as e:
            if e.status == 401:
                self._token_until = 0.0  # fetch a new token next time
            raise
