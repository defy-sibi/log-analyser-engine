"""API tests: jobs run inline (JOB_INLINE) against a temporary SQLite database."""
from __future__ import annotations

import json
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import repo
from app.config import Settings
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    s = Settings(database_url=f"sqlite:///{tmp_path}/t.db", upload_dir=tmp_path / "up", ip_hash_salt="x" * 20,
                 job_inline=True, rate_limit_per_hour=5, feedback_enabled=True, max_upload_mb=5)
    app = create_app(s)
    with TestClient(app) as c:
        c.app_settings = s
        yield c


def upload(client, path, name=None):
    with open(path, "rb") as fh:
        return client.post("/api/reports", files={"file": (name or path.name, fh, "application/octet-stream")})


def wait_done(client, rid, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        s = client.get(f"/api/reports/{rid}/status").json()
        if s["status"] in ("done", "failed"):
            return s
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def test_upload_to_report(client, synth_dir):
    r = upload(client, synth_dir / "vibration.bin")
    assert r.status_code == 202
    rid = r.json()["report_id"]
    assert len(rid) == 22
    assert wait_done(client, rid)["status"] == "done"
    body = client.get(f"/api/reports/{rid}").json()
    assert body["overall"] == "warn" and body["checks"][0]["id"] == "vibration"
    assert "signals" not in body
    sig = client.get(f"/api/reports/{rid}/signals/vibration").json()
    assert [line["name"] for line in sig["lines"]] == ["VIBE.VibeX", "VIBE.VibeY", "VIBE.VibeZ"]
    assert max(len(line["t"]) for line in sig["lines"]) <= 2000
    assert sig["windows"][0][2] == "warn"
    assert not list(client.app_settings.upload_dir.glob("*.bin"))  # raw log deleted
    page = client.get(f"/r/{rid}")
    assert page.status_code == 200 and page.headers["x-robots-tag"] == "noindex"
    track = client.get(f"/api/reports/{rid}/signals/map").json()["track"]
    assert 2 <= len(track["t"]) <= 1000 and len(track["lat"]) == len(track["lon"]) == len(track["t"])
    assert all(-90 <= v <= 90 for v in track["lat"]) and track["t"] == sorted(track["t"])
    assert 'id="r-map"' in page.text and "data-map-tiles=" in page.text
    assert "server.arcgisonline.com" in page.headers["content-security-policy"]


def test_upload_errors(client, tmp_path, synth_dir):
    assert client.post("/api/reports").json()["error"]["code"] == "NO_FILE"
    txt = tmp_path / "notes.txt"
    txt.write_text("hi")
    assert upload(client, txt).json()["error"]["code"] == "NOT_BIN"
    fake = tmp_path / "fake.bin"
    fake.write_bytes(b"not a log at all")
    r = upload(client, fake)
    assert r.status_code == 415 and r.json()["error"]["code"] == "NOT_DATAFLASH"
    big = tmp_path / "big.bin"
    big.write_bytes(b"\xa3\x95" + b"\0" * (6 * 1024 * 1024))
    r = upload(client, big)
    assert r.status_code == 413 and "5 MB" in r.json()["error"]["message"]


def test_px4_upload_to_report(client, px4_dir):
    r = upload(client, px4_dir / "vibration.ulg")
    assert r.status_code == 202
    rid = r.json()["report_id"]
    assert wait_done(client, rid)["status"] == "done"
    body = client.get(f"/api/reports/{rid}").json()
    assert body["summary"]["vehicle"] == "PX4 multicopter"
    vib = next(c for c in body["checks"] if c["id"] == "vibration")
    assert vib["status"] == "warn" and vib["thresholds_used"]["warn_ms2"]["source"] == "px4_flight_review"
    sig = client.get(f"/api/reports/{rid}/signals/vibration").json()
    assert sig["lines"][0]["name"] == "Vibration level (vehicle_imu_status)"
    assert len(client.get(f"/api/reports/{rid}/signals/map").json()["track"]["t"]) >= 2
    fake = px4_dir.parent / "fake.ulg"
    fake.write_bytes(b"not a ulog")
    assert upload(client, fake).json()["error"]["code"] == "NOT_DATAFLASH"


def test_report_with_nan_is_served(client, px4_dir):
    """A NaN that slips into a stored report must come back as null, not a 500."""
    rid = upload(client, px4_dir / "no_gps.ulg").json()["report_id"]
    assert wait_done(client, rid)["status"] == "done"
    body = client.get(f"/api/reports/{rid}").json()
    ekf = next(c for c in body["checks"] if c["id"] == "ekf")
    assert ekf["status"] == "pass" and "not fused" in ekf["finding"]
    with client.app.state.engine.begin() as c:  # a report stored before the fix, with a raw NaN
        raw = json.loads(c.execute(text("SELECT body_json FROM report_bodies WHERE report_id = :id"),
                                   {"id": rid}).scalar_one())
        next(x for x in raw["checks"] if x["id"] == "ekf")["metrics"]["max_sh"][0] = float("nan")
        c.execute(text("UPDATE report_bodies SET body_json = :b WHERE report_id = :id"),
                  {"b": json.dumps(raw), "id": rid})
    r = client.get(f"/api/reports/{rid}")
    assert r.status_code == 200
    assert next(c for c in r.json()["checks"] if c["id"] == "ekf")["metrics"]["max_sh"][0] is None


def test_failed_job_reports_code(client, tmp_path):
    p = tmp_path / "junk.bin"
    p.write_bytes(b"\xa3\x95" + b"\x01" * 5000)
    rid = upload(client, p).json()["report_id"]
    s = wait_done(client, rid)
    assert s["status"] == "failed" and s["error"]["code"] in {"PARSE_FAILED", "UNSUPPORTED_VEHICLE"}
    assert client.get(f"/api/reports/{rid}").status_code == 409


def test_unknown_and_expired_are_404(client, synth_dir):
    assert client.get("/api/reports/doesnotexist/status").status_code == 404
    rid = upload(client, synth_dir / "healthy.bin").json()["report_id"]
    wait_done(client, rid)
    with client.app.state.engine.begin() as c:
        c.execute(text("UPDATE reports SET expires_at = :t WHERE id = :id"),
                  {"t": repo.iso(repo.now() - timedelta(seconds=1)), "id": rid})
    assert client.get(f"/api/reports/{rid}").status_code == 404
    with client.app.state.engine.begin() as c:
        assert repo.delete_expired(c, repo.now()) == 1
        assert c.execute(text("SELECT COUNT(*) FROM report_signals")).scalar_one() == 0  # cascade


def test_rate_limit(client, tmp_path):
    p = tmp_path / "x.txt"
    p.write_text("x")
    for _ in range(5):
        with client.app.state.engine.begin() as c:
            repo.record_upload(c, __import__("app.ratelimit", fromlist=["hash_ip"]).hash_ip("testclient", "x" * 20),
                               repo.now())
    r = upload(client, p)
    assert r.status_code == 429 and r.headers["retry-after"] == "3600"


def test_feedback(client, synth_dir):
    rid = upload(client, synth_dir / "gps_glitch.bin").json()["report_id"]
    wait_done(client, rid)
    ok = client.post(f"/api/reports/{rid}/feedback", json={"check_id": "gps", "verdict": "wrong", "comment": "x"})
    assert ok.status_code == 204
    assert client.post(f"/api/reports/{rid}/feedback", json={"check_id": "nope", "verdict": "wrong"}).status_code == 404
    assert client.post(f"/api/reports/{rid}/feedback", json={"check_id": "gps", "verdict": "meh"}).status_code == 422
    with client.app.state.engine.begin() as c:
        row = c.execute(text("SELECT check_status, verdict FROM feedback")).first()
    assert tuple(row) == ("fail", "wrong")


def test_health_and_security_headers(client):
    r = client.get("/api/health")
    assert r.json()["ok"] is True
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/").status_code == 200


def test_restart_marks_running_jobs_interrupted(tmp_path):
    s = Settings(database_url=f"sqlite:///{tmp_path}/r.db", upload_dir=tmp_path / "up", ip_hash_salt="x" * 20,
                 job_inline=True)
    with TestClient(create_app(s)) as c:
        with c.app.state.engine.begin() as conn:
            repo.create_report(conn, "stuck-report-id-000000", "a.bin", 10, repo.now())
    (tmp_path / "up" / "stuck-report-id-000000.bin").write_bytes(b"\xa3\x95")
    with TestClient(create_app(s)) as c:  # restart
        st = c.get("/api/reports/stuck-report-id-000000/status").json()
        assert st["status"] == "failed" and st["error"]["code"] == "INTERRUPTED"
        assert not list((tmp_path / "up").glob("*.bin"))


@pytest.mark.parametrize("target,code", [("sleep_job", "TIMEOUT"), ("crash_job", "INTERNAL")])
def test_runner_marks_stuck_or_crashed_jobs(tmp_path, monkeypatch, target, code):
    import asyncio

    from app import jobs
    from app.db import get_engine
    from app.migrate import migrate
    from tests.api import slow_job

    s = Settings(database_url=f"sqlite:///{tmp_path}/t.db", upload_dir=tmp_path, ip_hash_salt="x" * 20,
                 job_timeout_s=1)
    engine = get_engine(s.database_url)
    migrate(engine)
    log = tmp_path / "x.bin"
    log.write_bytes(b"\xa3\x95")
    with engine.begin() as c:
        repo.create_report(c, "r" * 22, "x.bin", 2, repo.now())
    monkeypatch.setattr(jobs, "run_job", getattr(slow_job, target))
    from app import observe

    observe.setup(s.obs_config(), stdout=False)
    runner = jobs.JobRunner(s)
    asyncio.run(runner._run(runner.spec("r" * 22, log, repo.iso(repo.now()), 2, "x.bin")))
    with engine.connect() as c:
        row = repo.report_row(c, "r" * 22)
    assert row.status == "failed" and row.error_code == code
    assert not log.exists()
    incident = (tmp_path / "logs" / "incidents.log").read_text()
    assert ("| job timed out |" if code == "TIMEOUT" else "| job process died |") in incident
    assert code == "TIMEOUT" or "exit_code=3 likely=INTERNAL" in incident
    assert "report=" + "r" * 22 in incident
    if code == "TIMEOUT":  # the killed job's own last lines come from the shared app.log
        assert "defy.jobs job started report=" in incident


def test_a_job_that_cannot_start_fails_and_deletes_the_log(tmp_path, synth_dir):
    class NoMemory:
        def Process(self, *a, **k):
            raise OSError("Cannot allocate memory")

    s = Settings(database_url=f"sqlite:///{tmp_path}/t.db", upload_dir=tmp_path / "up", ip_hash_salt="x" * 20)
    with TestClient(create_app(s)) as c:
        c.app.state.runner._ctx = NoMemory()
        rid = upload(c, synth_dir / "healthy.bin").json()["report_id"]
        st = wait_done(c, rid)
        assert st["status"] == "failed" and st["error"]["code"] == "NOT_STARTED"
        assert not list((tmp_path / "up").glob("*.bin"))


def test_request_error_is_500_json_and_an_incident(client, monkeypatch, synth_dir):
    rid = upload(client, synth_dir / "healthy.bin").json()["report_id"]
    wait_done(client, rid)

    def boom(*a, **k):
        raise RuntimeError("database fell over")

    monkeypatch.setattr(repo, "get_body", boom)
    r = client.get(f"/api/reports/{rid}")
    assert r.status_code == 500 and r.json()["error"]["code"] == "INTERNAL"
    text = (client.app_settings.resolved_log_dir / "incidents.log").read_text()
    assert "| defy.web | request failed |" in text and f"path=/api/reports/{rid}" in text
    assert "RuntimeError: database fell over" in text


def test_ekf_limit_is_named_as_the_autopilot_names_it(client, synth_dir, px4_dir):
    for path, name in ((synth_dir / "healthy.bin", "variance"), (px4_dir / "healthy.ulg", "test_ratio")):
        rid = upload(client, path).json()["report_id"]
        wait_done(client, rid)
        ekf = next(c for c in client.get(f"/api/reports/{rid}").json()["checks"] if c["id"] == "ekf")
        assert list(ekf["thresholds_used"]) == [name] and name.replace("_", " ") in ekf["finding"]


def test_dji_logs_are_off_until_a_key_is_set(client, tmp_path):
    from tests.djilog import make_dji_flight
    p = make_dji_flight(tmp_path / "f.txt", version=10, seconds=20)
    assert upload(client, p).json()["error"]["code"] == "NOT_BIN"
    assert upload(client, p, "renamed.bin").json()["error"]["code"] == "NOT_DATAFLASH"
    assert "DJI" not in client.get("/").text


def test_dji_upload_to_report(tmp_path):
    from tests.djilog import make_dji_flight
    s = Settings(database_url=f"sqlite:///{tmp_path}/t.db", upload_dir=tmp_path / "up", ip_hash_salt="x" * 20,
                 job_inline=True, dji_api_key="secret-key")
    with TestClient(create_app(s)) as c:
        assert ".txt" in c.get("/").text and "secret-key" not in repr(s)
        r = upload(c, make_dji_flight(tmp_path / "f.txt", version=10))
        rid = r.json()["report_id"]
        assert wait_done(c, rid)["status"] == "done"
        body = c.get(f"/api/reports/{rid}").json()
        assert body["overall"] == "pass" and sum(x["unavailable"] for x in body["checks"]) == 5
        lines = c.get(f"/api/reports/{rid}/signals/battery").json()["lines"]
        assert [x["name"] for x in lines] == ["Battery voltage (V)", "Battery current (A)", "Lowest cell (V)", "Highest cell (V)"]
        notes = tmp_path / "notes.txt"
        notes.write_text("these are only my notes about the flight")
        r = upload(c, notes)
        assert r.status_code == 415 and "DJI (.txt)" in r.json()["error"]["message"]
        assert ".DAT" in upload(c, notes, "FLY001.DAT").json()["error"]["message"]
        assert not list((tmp_path / "up").glob("*"))


def test_job_spec_never_shows_the_dji_key():
    from app.jobs import JobSpec
    assert "secret" not in repr(JobSpec("r", "p", "t", 1, "db", 7, 0, dji_api_key="secret"))
