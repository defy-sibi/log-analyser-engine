"""GST on a report: tax split, GSTIN and state checks, and the contents of invoices and credit notes.

Buyers with no GST registration still have to give their state: for online services it must be on the invoice whatever
the amount, and it decides between CGST + SGST and IGST (CBIC Circular 242/36/2024-GST).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

IST = timezone(timedelta(hours=5, minutes=30))
STATES = {
    "35": "Andaman and Nicobar Islands", "37": "Andhra Pradesh", "12": "Arunachal Pradesh", "18": "Assam",
    "10": "Bihar", "04": "Chandigarh", "22": "Chhattisgarh", "26": "Dadra and Nagar Haveli and Daman and Diu",
    "07": "Delhi", "30": "Goa", "24": "Gujarat", "06": "Haryana", "02": "Himachal Pradesh",
    "01": "Jammu and Kashmir", "20": "Jharkhand", "29": "Karnataka", "32": "Kerala", "38": "Ladakh",
    "31": "Lakshadweep", "23": "Madhya Pradesh", "27": "Maharashtra", "14": "Manipur", "17": "Meghalaya",
    "15": "Mizoram", "13": "Nagaland", "21": "Odisha", "34": "Puducherry", "03": "Punjab", "08": "Rajasthan",
    "11": "Sikkim", "33": "Tamil Nadu", "36": "Telangana", "16": "Tripura", "09": "Uttar Pradesh",
    "05": "Uttarakhand", "19": "West Bengal"}
NO_LEGISLATURE = {"35", "04", "26", "38", "31"}  # union territories that charge UTGST instead of SGST
DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
PREFIX = {"invoice": "DFI", "credit_note": "DFC"}


def valid_gstin(gstin: str) -> bool:
    if not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", gstin) or gstin[:2] not in STATES:
        return False
    total = 0
    for i, ch in enumerate(gstin[:14]):
        n = DIGITS.index(ch) * (1 + i % 2)
        total += n // 36 + n % 36
    return DIGITS[-total % 36] == gstin[14]


@dataclass(frozen=True)
class Buyer:
    state: str  # two-digit GST state code
    name: str = ""
    address: str = ""
    gstin: str = ""


def check_buyer(state: str, name: str, address: str, gstin: str) -> tuple[Buyer | None, str | None]:
    """(buyer, None), or (None, error code)."""
    name, address = " ".join(name.split()), " ".join(address.split())
    gstin = re.sub(r"\s", "", gstin).upper()
    if not all(c.isprintable() and c <= "\xff" for c in name + address):
        return None, "BUYER_LETTERS"  # the invoice PDF's built-in font has no other letters
    if gstin:
        if not valid_gstin(gstin):
            return None, "BUYER_GSTIN"
        if not name or not address:
            return None, "BUYER_BUSINESS"
        state = gstin[:2]
    if state not in STATES:
        return None, "BUYER_STATE"
    return Buyer(state, name, address, gstin), None


def _paise(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), ROUND_HALF_UP)


def add_tax(price: str, rate: str) -> tuple[Decimal, Decimal]:
    """(tax, total). The tax is two equal halves, so the total is the same for buyers in every state."""
    tax = 2 * _paise(Decimal(price) * Decimal(rate) / 200)
    return tax, _paise(Decimal(price) + tax)


def tax_lines(total: Decimal, rate: str, seller_state: str, buyer_state: str) -> dict:
    """Split an amount that already includes GST into its taxable value and tax lines."""
    r = Decimal(rate)
    half = _paise(total * r / (200 + 2 * r))
    if seller_state == buyer_state:
        second = "UTGST" if seller_state in NO_LEGISLATURE else "SGST"
        taxes = [{"name": n, "rate": f"{(r / 2).normalize():f}", "amount": f"{half:.2f}"} for n in ("CGST", second)]
    else:
        taxes = [{"name": "IGST", "rate": f"{r.normalize():f}", "amount": f"{2 * half:.2f}"}]
    return {"taxable": f"{total - 2 * half:.2f}", "taxes": taxes, "total": f"{total:.2f}"}


def financial_year(at: datetime) -> str:
    d = at.astimezone(IST)
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def number(kind: str, fy: str, seq: int) -> str:
    """At most 16 characters, as GST rules require: DFI/26-27/000001."""
    return f"{PREFIX[kind]}/{fy}/{seq:06d}"


def date_label(at: datetime) -> str:
    return at.astimezone(IST).strftime("%d %b %Y")
