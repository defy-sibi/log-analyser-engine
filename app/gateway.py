"""What every payment provider client shares: one HTTP call, one error type, one answer format."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

TIMEOUT_S = 20


class PaymentError(Exception):
    """`issue` is the provider's own code, or UNREACHABLE when we got no usable answer."""

    def __init__(self, issue: str, status: int | None = None, detail: str | None = None):
        super().__init__(f"{issue} (HTTP {status}): {detail}")
        self.issue, self.status = issue, status


@dataclass
class Result:
    """Where one order stands. `declined` also covers orders that lapsed: the buyer needs a new one."""
    state: Literal["unpaid", "pending", "paid", "declined"]
    payment_id: str | None = None
    amount: Decimal | None = None
    currency: str | None = None


@dataclass
class Refund:
    refund_id: str
    payment_id: str
    amount: Decimal
    at: datetime


def send(method: str, url: str, data: bytes | None, headers: dict) -> dict:
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
        except (ValueError, OSError):
            body = {}
        err = body.get("error")
        if isinstance(err, dict):  # Razorpay
            raise PaymentError(err.get("code") or "HTTP_ERROR", e.code, err.get("description")) from e
        issue = (body.get("details") or [{}])[0].get("issue") or body.get("name") or err or "HTTP_ERROR"  # PayPal
        raise PaymentError(issue, e.code, f"debug id {body.get('debug_id')}") from e
    except (OSError, ValueError) as e:
        raise PaymentError("UNREACHABLE", None, repr(e)) from e
