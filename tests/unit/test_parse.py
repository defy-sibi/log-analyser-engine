import os

import pytest

from engine.context import armed_windows, build_context
from engine.parse import ParseError, parse_log
from engine.thresholds import load_thresholds
from tests.conftest import real_log


def test_synthetic_log_parses(synth_dir):
    log = parse_log(synth_dir / "healthy.bin")
    assert log.meta.vehicle == "ArduCopter" and log.meta.firmware == "4.5.7" and log.meta.firmware_ok
    assert log.meta.ekf_msg == "XKF"
    for name in ("VIBE", "GPS", "XKF4", "AHR2", "POWR", "BAT", "RCOU", "ATT", "CTUN", "MODE", "ARM", "PARM"):
        assert name in log.tables, name
    assert log.params["SERVO3_FUNCTION"] == 35
    assert log.tables["GPS"]["HDop"].iloc[0] == pytest.approx(0.7)  # scaled field read back in natural units


def test_truncated_log_still_parses(synth_dir, tmp_path):
    raw = (synth_dir / "healthy.bin").read_bytes()
    cut = tmp_path / "cut.bin"
    cut.write_bytes(raw[: int(len(raw) * 0.7)])
    log = parse_log(cut)
    _, ended_armed, _ = armed_windows(log)
    assert ended_armed and log.meta.duration_s < 300


def test_not_dataflash(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"hello world")
    with pytest.raises(ParseError) as e:
        parse_log(p)
    assert e.value.code == "NOT_DATAFLASH"


def test_header_then_garbage(tmp_path):
    p = tmp_path / "g.bin"
    p.write_bytes(b"\xa3\x95" + os.urandom(4096))
    with pytest.raises(ParseError) as e:
        parse_log(p)
    assert e.value.code in {"PARSE_FAILED", "UNSUPPORTED_VEHICLE"}


def test_no_arming_info_is_inferred(synth_dir):
    log = parse_log(synth_dir / "healthy.bin")
    del log.tables["ARM"], log.tables["EV"]
    ctx = build_context(log, load_thresholds())
    assert ctx.armed == [(0.0, log.meta.duration_s)] and ctx.notes


# ----------------------------------------------------------- real logs (skipped when absent)
def test_real_copter_47_partial_log():
    log = parse_log(real_log("largeprop-quad.bin"))
    assert log.meta.firmware == "4.7.0" and log.meta.ekf_msg is None
    ctx = build_context(log, load_thresholds())
    assert ctx.motor_channels == {1: 3, 2: 2, 3: 1, 4: 4}  # SERVO1..4_FUNCTION = 35,34,33,36
    assert ctx.armed[0][0] == 0.0  # log starts armed: first ARM row is a disarm


def test_real_arduplane_rejected():
    with pytest.raises(ParseError) as e:
        parse_log(real_log("pymavlink-test.BIN"))
    assert e.value.code == "UNSUPPORTED_VEHICLE" and e.value.detail == "ArduPlane"


def test_real_copter_33_legacy_layouts():
    log = parse_log(real_log("copter-3.3.2-energy.bin"))
    assert not log.meta.firmware_ok and log.meta.ekf_msg == "EKF"
    assert "BAT" in log.tables and log.tables["BAT"]["Volt"].median() < 20  # from CURR, centivolts scaled
