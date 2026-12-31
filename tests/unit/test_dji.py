"""DJI flight records: decryption, translation into the engine's tables, and which checks run."""
import json

import httpx
import pytest

from engine import analyse
from engine.parse import ParseError, log_format, parse_log
from tests.djilog import dji_reply, make_dji_flight

UNAVAILABLE = {"vibration", "ekf", "power", "attitude", "motors"}


@pytest.fixture()
def dji_service(monkeypatch):
    """Stands in for DJI's key service and records what we send it."""
    calls = []

    def post(url, json, headers, **kw):  # noqa: A002
        calls.append({"url": url, "json": json, "headers": headers})
        return httpx.Response(post.status, json=post.reply)
    post.status, post.reply, post.calls = 200, dji_reply(), calls
    monkeypatch.setattr(httpx, "post", post)
    return post


def report(tmp_path, *faults, **kw):
    r = analyse(make_dji_flight(tmp_path / "f.txt", set(faults), **kw), dji_api_key="k")
    return r, {c.id: c for c in r.checks}


def test_sniffing(tmp_path):
    p = make_dji_flight(tmp_path / "f.txt", seconds=20)
    assert log_format(p.read_bytes()[:16]) == "dji"
    for text in (b"just some notes, not a log", b"hi", b"\0" * 16, b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR", b"PK\x03\x04\x14\0\0\0\x08\0\0\0\0\0\0\0"):
        assert log_format(text[:16]) is None


@pytest.mark.parametrize("version", [6, 10, 13, 14])
def test_healthy_flight(tmp_path, dji_service, version):
    r, c = report(tmp_path, version=version)
    s = r.summary
    assert (s.vehicle, s.autopilot, s.firmware) == ("DJI Mini 4 Pro", "DJI", "")
    assert s.start_utc.isoformat() == "2025-10-09T08:53:20+00:00"
    assert s.duration_s == pytest.approx(119.9) and s.armed_s == pytest.approx(113, abs=0.3)
    assert s.max_alt_m == 30 and s.max_speed_ms == 3 and s.took_off and s.battery_used_mah == pytest.approx(952, abs=10)
    assert s.distance_m == pytest.approx(125, abs=5)
    assert r.overall == "pass"
    assert {i for i, x in c.items() if x.unavailable} == UNAVAILABLE
    assert all(c[i].status == "not_logged" and "DJI" in c[i].finding for i in UNAVAILABLE)
    assert [x.unavailable for x in r.checks] == [False] * 3 + [True] * 5  # greyed-out cards come last
    assert c["battery"].metrics["charge_cycles"][0] == 12 and c["battery"].metrics["battery_health"][0] == 97
    assert "track" in r.signals["map"]
    assert len(dji_service.calls) == (version >= 13)


@pytest.mark.parametrize("fault, check, status, words", [
    ("cells", "battery", "warn", "Cells drifted 0.20 V apart at 0:50"),
    ("hot", "battery", "warn", "Battery reached 65 degC"),
    ("low_volt", "battery", "warn", "Dropped to"),
    ("weak_gps", "gps", "warn", "Satellites dropped to 5"),
    ("indoor", "gps", "not_logged", "No GPS fix"),
    ("signal_lost", "failsafes", "fail", "Remote signal lost"),
    ("motor_blocked", "failsafes", "fail", "Motor blocked in flight at 0:50"),
    ("vibrating", "failsafes", "warn", "strong vibration"),
])
def test_faults(tmp_path, dji_service, fault, check, status, words):
    r, c = report(tmp_path, fault)
    assert c[check].status == status and words in c[check].finding
    assert not c[check].unavailable
    others = {"battery", "gps", "failsafes"} - {check}
    assert all(c[o].status == "pass" for o in others)


def test_timeline_and_app_messages(tmp_path, dji_service):
    r, _ = report(tmp_path, "signal_lost")
    texts = [e.text for e in r.events]
    assert {"Motors started", "Took off", "Landed", "Motors stopped", "Mode: Return to home",
            "Alert: Remote controller signal lost"} <= set(texts)


def test_two_packs_use_the_weaker_one(tmp_path, dji_service):
    r, c = report(tmp_path, "two_packs", product=170)
    m = c["battery"].metrics
    assert r.summary.vehicle == "DJI Matrice 350 RTK" and m["packs"][0] == 2 and m["max_current"][0] == 12
    assert m["min_v"][0] < 7.3


def test_log_that_stops_in_the_air_says_so(tmp_path, dji_service):
    r, _ = report(tmp_path, "cut")
    assert any("still in the air, 30 m" in n for n in r.notes)


def test_only_locked_keys_go_to_dji(tmp_path, dji_service, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    report(tmp_path)
    sent = dji_service.calls[0]
    assert sent["url"].startswith("https://dev.dji.com/") and sent["headers"]["Api-Key"] == "k"
    assert set(sent["json"]) == {"version", "department", "keychainsArray"}
    assert {k for g in sent["json"]["keychainsArray"] for e in g for k in e} == {"featurePoint", "aesCiphertext"}
    assert len(json.dumps(sent["json"])) < 3000 and not (tmp_path / "cache").exists()  # and no keys kept on disk


def test_failures(tmp_path, dji_service):
    p = make_dji_flight(tmp_path / "f.txt", seconds=20)

    def code(key="k", path=p):
        with pytest.raises(ParseError) as e:
            parse_log(path, dji_api_key=key)
        return e.value.code
    assert code(key="") == "DJI_UNAVAILABLE"
    dji_service.reply = dji_reply(skip=(1,))
    assert code() == "DJI_UNAVAILABLE"
    dji_service.status = 403
    assert code() == "DJI_UNAVAILABLE"
    raw = bytearray(p.read_bytes())
    raw[10] = 15
    new = tmp_path / "new.txt"
    new.write_bytes(raw)
    assert code(path=new) == "DJI_TOO_NEW"
    cut = tmp_path / "cut.txt"
    cut.write_bytes(p.read_bytes()[:300])
    assert code(path=cut) == "PARSE_FAILED"


def test_missing_battery_key_hides_only_the_battery(tmp_path, dji_service):
    dji_service.reply = dji_reply(skip=(13,))
    _, c = report(tmp_path)
    assert c["battery"].status == "not_logged" and not c["battery"].unavailable and c["gps"].status == "pass"
