"""Observability: app log, incident log with context, rotation, rate-limited email alerts."""
import logging

from app import observe
from scripts.incidents import read_blocks


class FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout=None):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


def test_error_becomes_incident_with_lines_before_it(tmp_path):
    observe.setup(observe.ObsConfig(log_dir=str(tmp_path)), stdout=False)
    log = logging.getLogger("defy.test")
    with observe.context(report="abc123"):
        log.info("parsed", extra={"firmware": "1.15.2"})
        try:
            {}["missing"]
        except KeyError:
            log.exception("job failed")
    app_log = (tmp_path / "app.log").read_text()
    assert "parsed report=abc123 firmware=1.15.2" in app_log
    text = (tmp_path / "incidents.log").read_text()
    assert text.startswith("=== ") and "| ERROR | defy.test | job failed | id=" in text
    assert "context: report=abc123" in text
    assert "KeyError: 'missing'" in text  # traceback
    assert "INFO    defy.test parsed report=abc123 firmware=1.15.2" in text  # the line before it
    (b,) = read_blocks(tmp_path)
    assert b[1] == "defy.test: job failed"


def test_warnings_are_not_incidents(tmp_path):
    observe.setup(observe.ObsConfig(log_dir=str(tmp_path)), stdout=False)
    logging.getLogger("defy.test").warning("log rejected", extra={"code": "NOT_DATAFLASH"})
    assert not (tmp_path / "incidents.log").exists()
    assert "log rejected code=NOT_DATAFLASH" in (tmp_path / "app.log").read_text()


def test_rotation(tmp_path):
    f = observe.LockedFile(tmp_path / "x.log", max_bytes=100, backups=2)
    for i in range(10):
        f.write(f"line {i:02d} " + "x" * 30 + "\n")
    assert (tmp_path / "x.log.1").exists() and (tmp_path / "x.log.2").exists()
    assert not (tmp_path / "x.log.3").exists()
    assert "line 09" in (tmp_path / "x.log").read_text()


def test_email_alerts_are_rate_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(observe.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    cfg = observe.ObsConfig(log_dir=str(tmp_path), alert=observe.AlertConfig(to="me@example.com", host="smtp.test"))
    observe.setup(cfg, stdout=False)
    log = logging.getLogger("defy.test")
    log.error("job timed out")
    log.error("job timed out")  # same kind within 15 min: counted, not sent
    log.error("disk space low")  # a different kind: sent
    observe.flush_alerts(5)
    assert [m["Subject"] for m in FakeSMTP.sent] == ["[Defy] defy.test: job timed out",
                                                    "[Defy] defy.test: disk space low"]
    monkeypatch.setattr(observe, "ALERT_EVERY_S", 0)
    log.error("job timed out")
    observe.flush_alerts(5)
    assert len(FakeSMTP.sent) == 3 and "+1 more of this kind" in FakeSMTP.sent[-1].get_content()


def test_failed_email_does_not_break_logging(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("no network")

    monkeypatch.setattr(observe.smtplib, "SMTP", boom)
    cfg = observe.ObsConfig(log_dir=str(tmp_path), alert=observe.AlertConfig(to="me@example.com", host="smtp.test"))
    observe.setup(cfg, stdout=False)
    logging.getLogger("defy.test").error("something broke")
    observe.flush_alerts(5)
    assert "something broke" in (tmp_path / "incidents.log").read_text()
    assert "alert email failed: no network" in (tmp_path / "app.log").read_text()
