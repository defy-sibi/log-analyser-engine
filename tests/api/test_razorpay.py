"""The Razorpay paywall. Unlike PayPal, the buyer has already been charged when they come back."""
from __future__ import annotations

import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import payments, razorpay, repo
from app.cleanup import run_once
from app.config import Settings
from app.main import create_app
from tests.api.test_api import upload, wait_done
from tests.fake_razorpay import KEY, SECRET, FakeRazorpay

SITE = "https://logs.example.test"
SELLER = {"seller_name": "Test Drones", "seller_gstin": "27AAPFU0939F1ZV", "seller_address": "1 Test Road, Pune 411001",
          "seller_email": "help@example.test", "seller_phone": "+91 90000 00000"}


def settings(tmp_path, **kw):
    return Settings(**{"database_url": f"sqlite:///{tmp_path}/t.db", "upload_dir": tmp_path / "up",
                       "ip_hash_salt": "x" * 20, "job_inline": True, "razorpay_key_id": KEY,
                       "razorpay_key_secret": SECRET, "public_base_url": SITE, **SELLER, **kw})


@pytest.fixture()
def rz(monkeypatch):
    fake = FakeRazorpay()
    monkeypatch.setattr(razorpay, "HOST", fake.url)
    yield fake
    fake.close()


@pytest.fixture()
def client(tmp_path, rz):
    with TestClient(create_app(settings(tmp_path)), follow_redirects=False) as c:
        yield c


@pytest.fixture()
def rid(client, synth_dir):
    r = upload(client, synth_dir / "vibration.bin").json()["report_id"]
    assert wait_done(client, r)["status"] == "done"
    return r


def report(client, rid):
    return client.get(f"/api/reports/{rid}").json()


def checkout(client, rid, **buyer):
    return client.post(f"/api/reports/{rid}/checkout", json=buyer or {"state": "29"})


def come_back(client, url):
    r = client.get(url.removeprefix(SITE))
    assert r.status_code == 303
    return r.headers["location"]


def sweep(client):
    payments.hourly(client.app.state.engine, client.app.state.settings, client.app.state.provider)


def set_expiry(client, rid, at):
    with client.app.state.engine.begin() as c:
        c.execute(text("UPDATE reports SET expires_at = :e WHERE id = :id"), {"e": repo.iso(at), "id": rid})


def test_pay_unlocks(client, rz, rid):
    locked = report(client, rid)
    assert locked["locked"] and locked["total"] == "₹116.82" and locked["states"]["29"] == "Karnataka" and locked["pay_on"] == "Razorpay" and "UPI" in locked["pay_methods"]
    assert client.get(f"/api/reports/{rid}/signals/map").status_code == 402
    assert "₹116.82 (₹99 + 18% GST) per report" in client.get("/").text
    assert checkout(client, rid).json()["url"] == f"{rz.url}/pay/plink_1"
    link = rz.links["plink_1"]
    assert (link["amount"], link["currency"], link["accept_partial"]) == (11682, "INR", False)
    assert link["expire_by"] <= time.time() + 30 * 60 and link["callback_url"] == f"{SITE}/r/{rid}/paid"
    assert come_back(client, rz.pay("plink_1")) == f"/r/{rid}"
    assert "checks" in report(client, rid) and client.get(f"/api/reports/{rid}/signals/map").status_code == 200
    with client.app.state.engine.begin() as c:
        p = repo.latest_payment(c, rid)
    assert (p.status, p.capture_id, p.amount, p.currency) == ("paid", "pay_plink_1", "116.82", "INR")
    assert checkout(client, rid).json()["url"] == f"/r/{rid}" and len(rz.links) == 1


def test_paid_then_closed_the_tab(client, rz, rid):
    checkout(client, rid)
    rz.pay("plink_1")
    assert "checks" in report(client, rid)  # just opening the report is enough


def test_paid_and_never_came_back(client, rz, rid):
    checkout(client, rid)
    rz.pay("plink_1")
    sweep(client)
    with client.app.state.engine.begin() as c:
        assert repo.get_status(c, rid).locked == 0


def test_report_outlives_the_payment(client, rz, rid, tmp_path):
    set_expiry(client, rid, repo.now() + timedelta(minutes=2))
    checkout(client, rid)
    rz.pay("plink_1")
    with client.app.state.engine.begin() as c:
        assert repo.get_status(c, rid).expires_at > repo.iso(repo.now() + timedelta(hours=23))
    run_once(tmp_path / "up", client.app.state.engine)
    body = report(client, rid)
    assert "checks" in body and body["expires_at"] > repo.iso(repo.now() + timedelta(days=6))


def test_only_one_link_can_be_open(client, rz, rid):
    assert checkout(client, rid).json()["url"] == checkout(client, rid).json()["url"] and len(rz.links) == 1
    rz.links["plink_1"]["status"] = "expired"
    assert checkout(client, rid).json()["url"].endswith("plink_2")


def test_forged_return_unlocks_nothing(client, rz, rid):
    checkout(client, rid)
    fake = (f"/r/{rid}/paid?razorpay_payment_link_id=plink_1&razorpay_payment_link_status=paid&razorpay_payment_id=pay_x"
            "&razorpay_payment_link_reference_id=x&razorpay_signature=")
    for sig in ("0" * 64, "", "%C3%A9"):
        assert come_back(client, fake + sig).endswith("?payment=unpaid")
    assert report(client, rid)["locked"] and not report(client, rid)["payment_pending"]


def test_another_reports_payment_is_refused(client, rz, rid, synth_dir):
    other = upload(client, synth_dir / "healthy.bin").json()["report_id"]
    wait_done(client, other)
    checkout(client, rid)
    back = rz.pay("plink_1").replace(f"/r/{rid}/", f"/r/{other}/")
    assert come_back(client, back).endswith("?payment=unpaid") and report(client, other)["locked"]


def test_capture_lags_behind(client, rz, rid):
    checkout(client, rid)
    back = rz.pay("plink_1", captured=False)
    assert come_back(client, back).endswith("?payment=pending")
    assert report(client, rid)["payment_pending"] and checkout(client, rid).status_code == 409
    rz.pay("plink_1")
    assert "checks" in report(client, rid)


def test_wrong_amount_stays_locked(client, rz, rid):
    checkout(client, rid)
    back = rz.pay("plink_1")
    rz.links["plink_1"]["amount_paid"] = 100
    assert come_back(client, back).endswith("?payment=pending") and report(client, rid)["locked"]


def test_razorpay_down(client, rz, rid):
    checkout(client, rid)
    back = rz.pay("plink_1")
    rz.down = True
    assert come_back(client, back).endswith("?payment=unknown")
    assert report(client, rid)["locked"]  # the page still loads
    again = checkout(client, rid)
    assert again.status_code == 502 and again.json()["error"]["code"] == "PAYMENT_UNAVAILABLE" and len(rz.links) == 1
    sweep(client)
    rz.down = False
    assert "checks" in report(client, rid)


def test_switching_from_test_to_live_keys(client, rz, rid):
    checkout(client, rid)
    rz.links["plink_live"] = rz.links.pop("plink_1")
    assert checkout(client, rid).json()["url"].endswith("plink_2")


@pytest.mark.parametrize("bad", [{"razorpay_key_secret": ""}, {"report_currency": "USD"}, {"report_price": "0.5"},
                                 {"report_price": "99.999"}, {"public_base_url": ""},
                                 {"gst_rate": "x"}, {"gst_rate": "0"},
                                 {"paypal_client_id": "a", "paypal_client_secret": "b"}])
def test_bad_settings_are_refused(tmp_path, bad):
    with pytest.raises(ValueError):
        settings(tmp_path, **bad)


def test_secret_stays_out_of_logs(tmp_path):
    assert SECRET not in repr(settings(tmp_path))


def test_locked_dji_report_says_which_checks_it_covers(tmp_path, rz):
    from tests.djilog import make_dji_flight
    with TestClient(create_app(settings(tmp_path, dji_api_key="k"))) as c:
        rid = upload(c, make_dji_flight(tmp_path / "f.txt", version=10)).json()["report_id"]
        wait_done(c, rid)
        d = c.get(f"/api/reports/{rid}").json()
        assert d["locked"] and d["checks_total"] == 8
        assert sorted(d["checks_ran"]) == ["Battery", "Events and failsafes", "GPS"]
        assert d["autopilot"] == "DJI" and d["checks_not_run"] == []
        assert sorted(d["checks_unavailable"]) == ["Attitude tracking", "Estimator (EKF)", "Motor output", "Power", "Vibration"]
        assert "We send it the locked keys" in c.get("/privacy").text and "DJI drone" in c.get("/terms").text


def test_locked_report_counts_only_the_checks_that_gave_a_result(tmp_path, rz, monkeypatch):
    from engine.checks.gps import GpsCheck
    from tests.synth import make_flight

    def crash(self, ctx):
        raise RuntimeError("a bug")

    monkeypatch.setattr(GpsCheck, "run", crash)
    make_flight(tmp_path / "f.bin", duration=60, rate=4)
    raw = (tmp_path / "f.bin").read_bytes()
    (tmp_path / "f.bin").write_bytes(raw.replace(b"TimeUS,IMU,VibeX", b"TimeUS,IMUxVibeX", 1))
    with TestClient(create_app(settings(tmp_path))) as c:
        rid = upload(c, tmp_path / "f.bin").json()["report_id"]
        wait_done(c, rid)
        d = c.get(f"/api/reports/{rid}").json()
    assert d["locked"] and d["checks_total"] == 8 and len(d["checks_ran"]) == 6
    why = {x["title"]: x["reason"] for x in d["checks_not_run"]}
    assert why == {"GPS": "This check could not run on this log",
                   "Vibration": "The log has VIBE entries, but that section is damaged and couldn't be read"}
