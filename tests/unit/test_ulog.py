"""PX4 ULog parsing: translation into the engine's tables, version handling and rejections."""
import pytest

from engine.context import build_context
from engine.parse import ParseError, log_format, parse_log
from engine.thresholds import load_thresholds
from tests.conftest import real_log
from tests.synth_px4 import _define, _version
from tests.ulogw import ULogWriter


def test_format_sniffing():
    assert log_format(b"\xa3\x95\x80") == "dataflash"
    assert log_format(b"ULog\x01\x12\x35\x01") == "ulog"
    assert log_format(b"hello world") is None


def test_px4_log_maps_onto_engine_tables(px4_dir):
    log = parse_log(px4_dir / "healthy.ulg")
    m = log.meta
    assert (m.autopilot, m.vehicle, m.firmware, m.board) == ("PX4", "PX4 multicopter", "1.14.3", "PX4_FMU_V6C")
    assert m.firmware_ok and m.start_utc is not None and 290 < m.duration_s < 301
    for name in ("ARM", "VIBE", "GPS", "XKF4", "POWR", "CTUN", "ATT", "RCOU", "BAT", "MODE", "LAND"):
        assert name in log.tables, name
    assert {"Vibe", "Clip", "IMU"} <= set(log.tables["VIBE"].columns)
    assert {"DesRoll", "Roll", "DesPitch", "Pitch"} <= set(log.tables["ATT"].columns)
    assert log.motor_map == {1: 1, 2: 2, 3: 3, 4: 4}
    rc = log.tables["RCOU"]
    assert rc["C1"].min() >= 1000 and rc["C1"].max() <= 2000  # NaN (disarmed) filled as motor off
    assert log.labels["VIBE.Vibe"].startswith("Vibration level")
    assert any("Armed by RC" in text for _, text in log.texts)


def test_px4_context_uses_land_detector_and_px4_thresholds(px4_dir):
    log = parse_log(px4_dir / "healthy.ulg")
    ctx = build_context(log, load_thresholds())
    assert len(ctx.armed) == 1 and len(ctx.flying) == 1
    s, e = ctx.flying[0]
    assert 9 < s < 12 and e < log.meta.duration_s - 8
    used = ctx.cfg.get("vibration.warn_ms2")
    assert used.value == pytest.approx(4.905) and used.source == "px4_flight_review"
    assert ctx.cfg.get("gps.sats_warn").source == "defy_starting_value"
    assert ctx.cfg.resolve("ekf.variance", {"FS_EKF_THRESH": 0.5}).value == 1.0  # ArduPilot param ignored


def test_failsafes_only_count_while_armed(tmp_path):
    """PX4 flags 'RC lost' on the bench with no radio; that must not fail the report."""
    w = ULogWriter()
    w.info("ver_sw_release", "uint32_t", _version(1, 14, 0))
    _define(w)
    for i in range(60):
        ts = i * 1_000_000 + 1
        armed = 10 <= i < 40
        w.data("vehicle_status", ts, arming_state=2 if armed else 1, vehicle_type=1)
        w.data("failsafe_flags", ts, manual_control_signal_lost=not (5 <= i < 45))
    p = tmp_path / "bench.ulg"
    w.save(p)
    log = parse_log(p)
    assert "ERR" not in log.tables  # lost before arming, back before disarming: never a change while armed


@pytest.mark.parametrize("kind,field,detail", [
    ("vtol", {"is_vtol": True, "vehicle_type": 1}, "PX4 VTOL"),
    ("plane", {"vehicle_type": 2}, "PX4 fixed-wing"),
])
def test_non_multicopter_px4_rejected(tmp_path, kind, field, detail):
    w = ULogWriter()
    w.info("ver_sw_release", "uint32_t", _version(1, 14, 0))
    _define(w)
    w.data("vehicle_status", 1, arming_state=2, **field)
    p = tmp_path / f"{kind}.ulg"
    w.save(p)
    with pytest.raises(ParseError) as e:
        parse_log(p)
    assert e.value.code == "UNSUPPORTED_VEHICLE" and e.value.detail == detail


def test_truncated_ulog_still_parses(px4_dir, tmp_path):
    raw = (px4_dir / "healthy.ulg").read_bytes()
    cut = tmp_path / "cut.ulg"
    cut.write_bytes(raw[: int(len(raw) * 0.6) + 3])  # power loss mid-message
    log = parse_log(cut)
    assert 150 < log.meta.duration_s < 200


def test_real_cube_orange_vtol_rejected():
    with pytest.raises(ParseError) as e:
        parse_log(real_log("sample_log_small.ulg"))
    assert e.value.code == "UNSUPPORTED_VEHICLE" and e.value.detail == "PX4 VTOL"


def test_real_px4_116_fields():
    log = parse_log(real_log("position_setpoint_triplet.ulg"))
    assert log.meta.firmware == "1.16.0" and log.meta.board == "CUAV_X7PRO"
    assert sorted(log.motor_map) == list(range(1, 9))  # octocopter, CA_ROTOR_COUNT = 8
    assert log.tables["GPS"]["Lat"].between(-90, 90).all()


def test_ground_test_is_called_out(px4_dir):
    from engine import analyse
    from engine.models import Status

    r = analyse(px4_dir / "ground_test.ulg")
    assert r.summary.took_off is False and r.notes[0].startswith("Armed for")
    assert r.summary.battery_used_mah is None  # current sensor not reporting: blank, not 0
    assert r.overall == Status.PASS  # checks that couldn't run don't hide the ones that passed
    flown = analyse(px4_dir / "healthy.ulg")
    assert flown.summary.took_off is True and flown.summary.battery_used_mah > 0


def test_overall_status():
    from engine.models import Status, overall_status

    assert overall_status(["pass", "not_logged"]) == Status.PASS
    assert overall_status(["not_logged", "not_logged"]) == Status.NOT_LOGGED
    assert overall_status(["warn", "not_logged", "pass"]) == Status.WARN
    assert overall_status(["warn", "error"]) == Status.ERROR
    assert overall_status(["fail", "error"]) == Status.FAIL
