# ruff: noqa: F811 (pytest fixtures imported from test_razorpay)
"""GST: price, invoices, credit notes after a refund, and the policy pages."""
from __future__ import annotations

import os
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import gst, invoices, repo
from app.cleanup import sweep_uploads
from app.main import create_app
from tests.api.test_razorpay import SELLER, checkout, client, come_back, rid, rz, settings, sweep  # noqa: F401
from tests.api.test_razorpay import report as get_report


def buy(client, rz, rid, **buyer):
    link = checkout(client, rid, **buyer).json()["invoice"]
    come_back(client, rz.pay("plink_1"))
    return link


def docs(client):
    with client.app.state.engine.begin() as c:
        return repo.tax_documents(c)


@pytest.mark.parametrize("price,tax,total", [("99", "17.82", "116.82"), ("1", "0.18", "1.18"), ("99.99", "18.00", "117.99")])
def test_tax_on_top_splits_back_exactly(price, tax, total):
    assert gst.add_tax(price, "18") == (Decimal(tax), Decimal(total))
    for state in ("27", "29"):
        assert gst.tax_lines(Decimal(total), "18", "27", state)["taxable"] == f"{Decimal(price):.2f}"


def test_every_price_splits_back_exactly():
    for paise in range(100, 60000, 7):
        price = Decimal(paise) / 100
        assert gst.tax_lines(gst.add_tax(str(price), "18")[1], "18", "27", "27")["taxable"] == f"{price:.2f}"


def test_gstin_check():
    assert gst.valid_gstin("27AAPFU0939F1ZV")
    assert not any(map(gst.valid_gstin, ("27AAPFU0939F1ZW", "72AAPFU0939F1ZV", "27AAPFU0939F1Z", "")))


def test_consumer_in_another_state(client, rz, rid):
    link = checkout(client, rid).json()["invoice"]
    assert client.get(link).status_code == 404  # nothing to show until it is paid
    come_back(client, rz.pay("plink_1"))
    page = client.get(link)
    assert page.headers["cache-control"] == "no-store" and page.headers["x-robots-tag"] == "noindex"
    for part in ("Tax invoice", "DFI/", "/000001", "IGST 18%", "17.82", "99.00", "116.82", "Karnataka (29)", "Consumer",
                 "27AAPFU0939F1ZV", "SAC 998439", "pay_plink_1"):
        assert part in page.text, part
    assert "CGST" not in page.text and "invoice" not in str(get_report(client, rid)).lower()
    assert len(gst.number("invoice", "26-27", 1)) <= 16


def test_business_in_the_same_state(client, rz, rid):
    link = buy(client, rz, rid, name="A <b>Co</b>", address="2 Road", gstin="27aapfu0939f1zv")
    page = client.get(link).text
    assert "CGST 9%" in page and "SGST 9%" in page and page.count("8.91") >= 2 and "IGST" not in page
    assert "<b>Co" not in page and "Buyer" in page


@pytest.mark.parametrize("buyer,code", [
    ({"state": "99"}, "BUYER_STATE"), ({"name": "A"}, "BUYER_STATE"), ({"gstin": "27X"}, "BUYER_GSTIN"),
    ({"gstin": "27AAPFU0939F1ZV"}, "BUYER_BUSINESS"), ({"state": "29", "name": "अ"}, "BUYER_LETTERS")])
def test_bad_buyer_details(client, rz, rid, buyer, code):
    r = checkout(client, rid, **buyer)
    assert r.status_code == 422 and r.json()["error"]["code"] == code and not rz.links


def test_one_invoice_and_last_details_win(client, rz, rid):
    old = checkout(client, rid).json()["invoice"]
    new = buy(client, rz, rid, state="27", name="Second")
    sweep(client)
    assert len(docs(client)) == 1
    assert client.get(old).status_code == 404 and "Second" in client.get(new).text


def test_numbers_run_on(client, rz, rid):
    buy(client, rz, rid)
    with client.app.state.engine.begin() as c:
        for source in ("a", "b", "b"):
            repo.add_tax_document(c, "invoice", docs_fy(c), "x", source, {}, repo.now())
        repo.add_tax_document(c, "invoice", "99-00", "x", "c", {}, repo.now())
    assert [d.seq for d in docs(client)] == [1, 2, 3, 1]


def docs_fy(c):
    return repo.tax_documents(c)[0].fy


def test_refund_gets_one_credit_note(client, rz, rid):
    link = buy(client, rz, rid)
    rz.refund("pay_plink_1", 11682)
    rz.refund("pay_plink_1", 5000, status="pending")
    for n in range(120):
        rz.refund(f"pay_other_{n}", 100)  # other sales on the same account, more than one page
    sweep(client)
    sweep(client)
    notes = [d for d in docs(client) if d.kind == "credit_note"]
    assert len(notes) == 1 and '"total": "116.82"' in notes[0].body_json
    page = client.get(link).text
    assert "Credit note" in page and "Against invoice" in page and "DFC/" in page and "rfnd_1" in page
    assert "checks" in get_report(client, rid)
    with client.app.state.engine.begin() as c:
        rows = list(invoices.rows(c, "https://x"))
    assert [r[0] for r in rows] == ["invoice", "credit_note"] and rows[0][-1] == f"https://x{link}"
    assert all(len(r) == len(invoices.COLUMNS) for r in rows)


def test_financial_year_turns_over_in_india():
    from datetime import UTC, datetime
    assert gst.financial_year(datetime(2027, 3, 31, 18, 29, tzinfo=UTC)) == "26-27"
    assert gst.financial_year(datetime(2027, 3, 31, 18, 31, tzinfo=UTC)) == "27-28"


def test_cleanup_leaves_an_upload_in_progress(client, tmp_path):
    f = tmp_path / "up" / "half.bin"
    f.write_bytes(b"x")
    sweep_uploads(tmp_path / "up", client.app.state.engine)
    assert f.exists()
    os.utime(f, (time.time() - 7200,) * 2)
    sweep_uploads(tmp_path / "up", client.app.state.engine)
    assert not f.exists()


def test_policy_pages(client):
    for page in ("contact", "terms", "privacy", "refunds"):
        r = client.get(f"/{page}")
        assert r.status_code == 200 and SELLER["seller_name"] in r.text and f'href="/{page}"' in client.get("/").text
        assert SELLER["seller_gstin"] not in r.text  # it contains a sole proprietor's PAN
    assert "₹116.82 (₹99 + 18% GST)" in client.get("/terms").text and "Maharashtra" in client.get("/terms").text


def test_phone_is_optional(tmp_path, rz):
    with TestClient(create_app(settings(tmp_path, seller_phone=""))) as c:
        page = c.get("/contact").text
        assert "help@example.test" in page and "Phone" not in page and "or call" not in page
        assert "₹116.82" in c.get("/").text


@pytest.mark.parametrize("bad", [{"seller_email": ""}, {"seller_gstin": "27AAPFU0939F1ZA"}, dict.fromkeys(SELLER, "")])
def test_bad_seller_details_never_stop_the_site(tmp_path, bad, caplog):
    s = settings(tmp_path, **bad)
    assert s.seller_problem and not s.paywall
    with TestClient(create_app(s)) as c:
        assert c.get("/").status_code == 200 and "₹" not in c.get("/").text and c.get("/terms").status_code == 404


def test_no_policy_pages_without_seller_details(tmp_path):
    s = settings(tmp_path, razorpay_key_id="", razorpay_key_secret="", **dict.fromkeys(SELLER, ""))
    with TestClient(create_app(s)) as c:
        assert c.get("/terms").status_code == 404 and "/terms" not in c.get("/").text
