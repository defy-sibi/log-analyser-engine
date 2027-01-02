"""Paywall: what an unpaid visitor can see, and every way a payment can go."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import paypal, repo
from app.config import Settings
from app.main import create_app
from tests.api.test_api import upload, wait_done
from tests.fake_paypal import FakePayPal


def settings(tmp_path, **kw):
    return Settings(**{"database_url": f"sqlite:///{tmp_path}/t.db", "upload_dir": tmp_path / "up",
                       "ip_hash_salt": "x" * 20, "job_inline": True, "feedback_enabled": True, "paypal_client_id": "id",
                       "paypal_client_secret": "secret", "report_price": "1.07", "report_currency": "USD", "public_base_url": "https://logs.example.test/", **kw})


@pytest.fixture()
def pp(monkeypatch):
    fake = FakePayPal()
    monkeypatch.setitem(paypal.HOSTS, "sandbox", fake.url)
    yield fake
    fake.close()


@pytest.fixture()
def client(tmp_path, pp):
    with TestClient(create_app(settings(tmp_path)), follow_redirects=False) as c:
        yield c


@pytest.fixture()
def rid(client, synth_dir):
    r = upload(client, synth_dir / "vibration.bin").json()["report_id"]
    assert wait_done(client, r)["status"] == "done"
    return r


def report(client, rid):
    return client.get(f"/api/reports/{rid}").json()


def checkout(client, rid):
    return client.post(f"/api/reports/{rid}/checkout")


def buy(client, pp, rid):
    """Click unlock, approve on PayPal, come back. Returns where the browser ends up."""
    url = checkout(client, rid).json()["url"]
    back = pp.approve(url.split("/")[-1])
    assert back.startswith(f"https://logs.example.test/r/{rid}/paid?token=")
    r = client.get(back.removeprefix("https://logs.example.test"))
    assert r.status_code == 303
    return r.headers["location"]


def payment(client, rid):
    with client.app.state.engine.begin() as c:
        return repo.latest_payment(c, rid)


def test_locked_report_shows_only_the_verdict(client, rid):
    r = client.get(f"/api/reports/{rid}")
    body = r.json()
    assert body["locked"] is True and body["overall"] == "warn" and body["price"] == "$1.07"
    assert set(body) == {"locked", "report_id", "file_name", "overall", "expires_at", "price", "payment_pending",
                         "pay_on", "pay_methods", "total", "states", "policies", "checks_total", "checks_ran",
                         "checks_not_run", "checks_unavailable", "autopilot"}
    assert len(body["checks_ran"]) == body["checks_total"] == 8  # names only, no results
    assert body["checks_not_run"] == body["checks_unavailable"] == []
    assert r.headers["cache-control"] == "no-store"  # or the browser would show it locked after payment
    for check in ("vibration", "map"):
        s = client.get(f"/api/reports/{rid}/signals/{check}")
        assert s.status_code == 402 and s.json()["error"]["code"] == "LOCKED"
    fb = client.post(f"/api/reports/{rid}/feedback", json={"check_id": "vibration", "verdict": "wrong"})
    assert fb.status_code == 402
    assert "$1.07 per report" in client.get("/").text


def test_pay_unlocks_and_restarts_retention(client, pp, rid):
    soon = repo.iso(repo.now() + timedelta(minutes=5))
    with client.app.state.engine.begin() as c:
        c.execute(text("UPDATE reports SET expires_at = :e WHERE id = :id"), {"e": soon, "id": rid})
    assert buy(client, pp, rid) == f"/r/{rid}"
    body = report(client, rid)
    assert "locked" not in body and body["checks"][0]["id"] == "vibration" and body["expires_at"] > soon
    assert client.get(f"/api/reports/{rid}/signals/map").status_code == 200
    unit = pp.orders["ORDER1"]["purchase_units"][0]
    assert unit["amount"] == {"currency_code": "USD", "value": "1.07"} and unit["custom_id"] == rid
    p = payment(client, rid)
    assert (p.status, p.capture_id) == ("paid", "CAP-ORDER1")
    # Reloading the return page, or clicking unlock in an old tab, never charges again.
    client.get(f"/r/{rid}/paid?token=ORDER1")
    assert checkout(client, rid).json()["url"] == f"/r/{rid}"
    assert pp.capture_calls == 1 and len(pp.orders) == 1


def test_cancel_reuses_the_order(client, pp, rid):
    first, second = checkout(client, rid).json()["url"], checkout(client, rid).json()["url"]
    assert first == second and len(pp.orders) == 1
    assert client.get(f"/r/{rid}/paid?token=ORDER1").headers["location"].endswith("?payment=unpaid")
    assert report(client, rid)["locked"] and pp.capture_calls == 0


def test_approved_but_never_returned(client, pp, rid):
    pp.approve(checkout(client, rid).json()["url"].split("/")[-1])
    assert checkout(client, rid).json()["url"] == f"/r/{rid}"  # finishes the first order, no second one
    assert "checks" in report(client, rid) and len(pp.orders) == 1


def test_an_order_only_opens_its_own_report(client, pp, rid, synth_dir):
    other = upload(client, synth_dir / "healthy.bin").json()["report_id"]
    wait_done(client, other)
    checkout(client, rid)
    pp.approve("ORDER1")
    assert client.get(f"/r/{other}/paid?token=ORDER1").headers["location"].endswith("?payment=unpaid")
    assert client.get(f"/r/{other}/paid").headers["location"].endswith("?payment=unpaid")
    assert report(client, other)["locked"] and pp.capture_calls == 0


@pytest.mark.parametrize("issue", ["INSTRUMENT_DECLINED", "PAYEE_ACCOUNT_RESTRICTED"])
def test_refused_then_paid(client, pp, rid, issue):
    pp.capture_error = (422, issue)
    assert buy(client, pp, rid).endswith("?payment=declined")
    body = report(client, rid)
    assert body["locked"] and not body["payment_pending"]
    pp.capture_error = None
    assert buy(client, pp, rid) == f"/r/{rid}"
    assert len(pp.orders) == 2 and "checks" in report(client, rid)


def test_pending_then_cleared(client, pp, rid):
    pp.capture_status = "PENDING"
    assert buy(client, pp, rid).endswith("?payment=pending")
    assert report(client, rid)["payment_pending"] is True
    again = checkout(client, rid)
    assert again.status_code == 409 and again.json()["error"]["code"] == "PAYMENT_PENDING"
    pp.orders["ORDER1"]["purchase_units"][0]["payments"]["captures"][0]["status"] = "COMPLETED"
    assert "checks" in report(client, rid)


def test_lost_reply_after_charging(client, pp, rid):
    pp.drop_capture_reply = True
    assert buy(client, pp, rid).endswith("?payment=unknown")
    assert "checks" in report(client, rid) and pp.capture_calls == 1


def test_wrong_amount_is_not_accepted(client, pp, rid):
    pp.captured_value = "0.01"
    assert buy(client, pp, rid).endswith("?payment=pending")
    assert report(client, rid)["locked"]


def test_paypal_down(client, pp, rid, monkeypatch):
    monkeypatch.setattr(client.app.state.provider, "host", "http://127.0.0.1:1")
    r = checkout(client, rid)
    assert r.status_code == 502 and r.json()["error"]["code"] == "PAYMENT_UNAVAILABLE"


def test_expired_report_is_not_charged(client, pp, rid):
    checkout(client, rid)
    with client.app.state.engine.begin() as c:
        c.execute(text("UPDATE reports SET expires_at = '2020-01-01T00:00:00+00:00' WHERE id = :id"), {"id": rid})
    client.get(pp.approve("ORDER1").removeprefix("https://logs.example.test"))
    assert pp.capture_calls == 0 and checkout(client, rid).status_code == 404


def test_free_reports_stay_open(tmp_path, pp, synth_dir):
    with TestClient(create_app(settings(tmp_path, paypal_client_id="", paypal_client_secret=""))) as c:
        old = upload(c, synth_dir / "vibration.bin").json()["report_id"]
        wait_done(c, old)
        assert "checks" in report(c, old) and "per report" not in c.get("/").text
    with TestClient(create_app(settings(tmp_path))) as c:
        assert "checks" in report(c, old)
        new = upload(c, synth_dir / "vibration.bin").json()["report_id"]
        wait_done(c, new)
        assert report(c, new)["locked"]
    with TestClient(create_app(settings(tmp_path, sample_report_id=new))) as c:
        assert "checks" in report(c, new)


@pytest.mark.parametrize("bad", [{"paypal_client_secret": ""}, {"public_base_url": ""}, {"report_price": "free"},
                                 {"public_base_url": "http://logs.example.test"}, {"report_price": "0"}])
def test_bad_settings_are_refused(tmp_path, bad):
    with pytest.raises(ValueError):
        settings(tmp_path, **bad)


def test_secret_stays_out_of_logs(tmp_path):
    assert "topsecret" not in repr(settings(tmp_path, paypal_client_secret="topsecret"))
    assert json.dumps(str(settings(tmp_path))).count("secret'") == 0
