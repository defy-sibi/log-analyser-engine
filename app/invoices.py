"""Every invoice and credit note as CSV, for GST returns and to find a buyer's invoice link again.

    python -m app.invoices > invoices.csv
On the server: cd /opt/defy && sudo docker compose exec -T app python -m app.invoices > invoices.csv
"""
from __future__ import annotations

import csv
import json
import sys

from app import gst, repo
from app.config import get_settings
from app.db import get_engine

COLUMNS = ["type", "number", "date", "against", "buyer", "gstin", "place_of_supply", "sac", "taxable", "cgst", "sgst_utgst",
           "igst", "total", "payment_id", "refund_id", "link"]


def rows(conn, base_url: str):
    for d in repo.tax_documents(conn):
        b = json.loads(d.body_json)
        tax = {t["name"]: t["amount"] for t in b["taxes"]}
        token = repo.payment_by_order(conn, d.order_id).invoice_token
        yield [d.kind, gst.number(d.kind, d.fy, d.seq), b["date"], b.get("against", ""), text_cell(b["buyer"]["name"]),
               b["buyer"]["gstin"], b["place_of_supply"], b["sac"], b["taxable"], tax.get("CGST", ""),
               tax.get("SGST", tax.get("UTGST", "")), tax.get("IGST", ""), b["total"], b["payment_id"],
               b.get("refund_id", ""), f"{base_url}/invoice/{token}"]


def text_cell(value: str) -> str:
    """A buyer's name must not run as a formula when the file is opened in a spreadsheet."""
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


if __name__ == "__main__":
    s = get_settings()
    out = csv.writer(sys.stdout)
    out.writerow(COLUMNS)
    with get_engine(s.database_url).begin() as c:
        out.writerows(rows(c, s.public_base_url))
