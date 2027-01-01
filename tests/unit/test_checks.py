"""Each check: pass, warn, fail and not_logged on small synthetic tables."""
import numpy as np
import pandas as pd
import pytest

from engine.checks.attitude import AttitudeCheck
from engine.checks.base import shown
from engine.checks.battery import BatteryCheck
from engine.checks.ekf import EkfCheck
from engine.checks.failsafes import FailsafeCheck
from engine.checks.gps import GpsCheck
from engine.checks.motors import MotorCheck
from engine.checks.power import PowerCheck
from engine.checks.vibration import VibrationCheck
from engine.models import Status
from engine.registry import run_all
from tests.factories import const, make_ctx, noise, range_s, series, spike, step

T = range_s(0, 300, hz=10)


def err(*rows):
    return pd.DataFrame(rows, columns=["t", "Subsys", "ECode"])


def statuses(check, ctx):
    return check.run(ctx).status


# ---------------------------------------------------------------- vibration
def vibe(z, clip=0):
    return series(T, IMU=0, VibeX=noise(8, 1), VibeY=noise(8, 1), VibeZ=z, Clip=clip)


@pytest.mark.parametrize("z, expected", [
    (noise(12, 1), Status.PASS),
    (step(12, 45, at=100, until=130), Status.WARN),
    (step(12, 75, at=100, until=110), Status.FAIL),
    (spike(12, 50, at=100, width=0.3), Status.PASS),  # shorter than min_s
])
def test_vibration_levels(z, expected):
    r = VibrationCheck().run(make_ctx({"VIBE": vibe(z)}))
    assert r.status == expected


def test_vibration_warn_window_and_finding():
    r = VibrationCheck().run(make_ctx({"VIBE": vibe(step(12, 45, at=200, until=215))}))
    assert r.windows[0].start_s == pytest.approx(200, abs=0.2)
    assert "Z axis peaked" in r.finding and "3:20" in r.finding


def test_vibration_clipping_fails():
    r = VibrationCheck().run(make_ctx({"VIBE": vibe(noise(12, 1), clip=step(0, 150, at=100))}))
    assert r.status == Status.FAIL and r.metrics["clips_total"][0] == 150


def test_vibration_old_layout_clip0_2():
    df = series(T, VibeX=noise(8, 1), VibeY=noise(8, 1), VibeZ=noise(12, 1), Clip0=0, Clip1=0, Clip2=const(3))
    r = VibrationCheck().run(make_ctx({"VIBE": df}))
    assert r.status == Status.PASS


# ---------------------------------------------------------------- gps
def gps(nsats=const(18), hdop=const(0.7)):
    return series(T, I=0, Status=3, NSats=nsats, HDop=hdop, Lat=19.07, Lng=72.87, Spd=1.0)


def test_gps_pass_warn_fail():
    assert statuses(GpsCheck(), make_ctx({"GPS": gps()})) == Status.PASS
    assert statuses(GpsCheck(), make_ctx({"GPS": gps(nsats=step(18, 8, at=100, until=120))})) == Status.WARN
    assert statuses(GpsCheck(), make_ctx({"GPS": gps(hdop=step(0.7, 2.5, at=100, until=110))})) == Status.WARN
    ctx = make_ctx({"GPS": gps(), "ERR": err((150.0, 11, 2), (160.0, 11, 0))})
    r = GpsCheck().run(ctx)
    assert r.status == Status.FAIL and "2:30" in r.finding


def test_gps_short_dip_ignored():
    assert statuses(GpsCheck(), make_ctx({"GPS": gps(nsats=step(18, 8, at=100, until=103))})) == Status.PASS


# ---------------------------------------------------------------- ekf
def xkf4(sv=noise(0.1, 0.02), sp=noise(0.1, 0.02), sm=noise(0.1, 0.02), sh=const(0.05)):
    return series(T, C=0, SV=sv, SP=sp, SH=sh, SM=sm)


def test_ekf_pass_warn_fail():
    assert statuses(EkfCheck(), make_ctx({"XKF4": xkf4()})) == Status.PASS
    assert statuses(EkfCheck(), make_ctx({"XKF4": xkf4(sm=step(0.1, 0.9, at=50, until=52))})) == Status.WARN
    both = make_ctx({"XKF4": xkf4(sv=step(0.1, 1.2, at=50, until=53), sp=step(0.1, 1.2, at=50, until=53))})
    assert statuses(EkfCheck(), both) == Status.FAIL


def test_ekf_threshold_from_log_param():
    ctx = make_ctx({"XKF4": xkf4(sm=step(0.1, 0.7, at=50, until=52))}, params={"FS_EKF_THRESH": 0.6})
    r = EkfCheck().run(ctx)
    assert r.status == Status.WARN and r.thresholds_used["variance"].source == "log_param"


def test_ekf_errors_and_lane_switch():
    assert statuses(EkfCheck(), make_ctx({"XKF4": xkf4(), "ERR": err((100.0, 17, 1))})) == Status.FAIL
    assert statuses(EkfCheck(), make_ctx({"XKF4": xkf4(), "ERR": err((100.0, 24, 1))})) == Status.WARN


def test_ekf_leans():
    tables = {"XKF4": xkf4(), "XKF1": series(T, C=0, Roll=const(0)), "AHR2": series(T, Roll=step(0, 9, at=50, until=60))}
    assert statuses(EkfCheck(), make_ctx(tables)) == Status.WARN


# ---------------------------------------------------------------- power
def test_power_pass_warn():
    assert statuses(PowerCheck(), make_ctx({"POWR": series(T, Vcc=noise(5.1, 0.01))})) == Status.PASS
    assert statuses(PowerCheck(), make_ctx({"POWR": series(T, Vcc=spike(5.1, 4.7, at=100))})) == Status.WARN


def test_power_brownout_and_crash_exception():
    ctun = series(T, Alt=const(25))
    assert statuses(PowerCheck(), make_ctx({"CTUN": ctun}, ended_armed=True)) == Status.FAIL
    assert statuses(PowerCheck(), make_ctx({"CTUN": ctun}, ended_armed=False)) == Status.PASS
    crash = make_ctx({"CTUN": ctun, "ERR": err((290.0, 12, 1))}, ended_armed=True)
    assert statuses(PowerCheck(), crash) == Status.PASS


# ---------------------------------------------------------------- failsafes
def test_failsafes():
    assert statuses(FailsafeCheck(), make_ctx({})) == Status.PASS
    assert statuses(FailsafeCheck(), make_ctx({"ERR": err((10.0, 5, 1), (20.0, 5, 0))})) == Status.FAIL
    assert statuses(FailsafeCheck(), make_ctx({"ERR": err((10.0, 3, 4))})) == Status.WARN
    # GPS and EKF errors belong to their own checks
    assert statuses(FailsafeCheck(), make_ctx({"ERR": err((10.0, 11, 2), (11.0, 17, 1))})) == Status.PASS


# ---------------------------------------------------------------- attitude
def att(roll_err=const(0.0)):
    df = series(T, DesRoll=noise(0, 2), DesPitch=noise(0, 2))
    e = roll_err.fn(T)
    df["Roll"] = df["DesRoll"] + e
    df["Pitch"] = df["DesPitch"]
    return df


def test_attitude_pass_warn_fail_and_no_flight():
    assert statuses(AttitudeCheck(), make_ctx({"ATT": att()})) == Status.PASS
    assert statuses(AttitudeCheck(), make_ctx({"ATT": att(step(0, 15, at=100, until=103))})) == Status.WARN
    r = AttitudeCheck().run(make_ctx({"ATT": att(step(0, 45, at=180, until=190))}))
    assert r.status == Status.FAIL and "3:00" in r.finding
    assert statuses(AttitudeCheck(), make_ctx({"ATT": att()}, flying=[])) == Status.NOT_LOGGED


# ---------------------------------------------------------------- motors
def rcou(m3=const(1500)):
    return series(T, C1=noise(1500, 5), C2=noise(1500, 5), C3=m3, C4=noise(1500, 5))


def test_motors_pass_warn_fail_not_logged():
    assert statuses(MotorCheck(), make_ctx({"RCOU": rcou()})) == Status.PASS
    assert statuses(MotorCheck(), make_ctx({"RCOU": rcou(const(1590))})) == Status.WARN  # 18% harder
    assert statuses(MotorCheck(), make_ctx({"RCOU": rcou(step(1500, 2000, at=200, until=205))})) == Status.FAIL
    no_map = make_ctx({"RCOU": rcou()}, motor_channels={}, params={"SERVO1_FUNCTION": 1})
    assert statuses(MotorCheck(), no_map) == Status.NOT_LOGGED


def test_motors_respects_channel_map():
    # motor 1 is on output 3: a saturated output 3 is reported as motor 1
    r = MotorCheck().run(make_ctx({"RCOU": rcou(step(1500, 2000, at=200, until=205))},
                                  motor_channels={1: 3, 2: 2, 3: 1, 4: 4}))
    assert r.finding.startswith("Motor 1 at maximum output")


# ---------------------------------------------------------------- battery
def bat(volt=const(16.0)):
    return series(T, Inst=0, Volt=volt, Curr=const(15), CurrTot=range_s(0, 300, 10) * 4)


def test_battery_pass_warn_fail():
    assert statuses(BatteryCheck(), make_ctx({"BAT": bat()}, params={"BATT_LOW_VOLT": 14})) == Status.PASS
    low = make_ctx({"BAT": bat(step(16, 13.5, at=200))}, params={"BATT_LOW_VOLT": 14})
    assert statuses(BatteryCheck(), low) == Status.WARN
    fs = make_ctx({"BAT": bat(), "ERR": err((250.0, 6, 1))}, params={"BATT_LOW_VOLT": 14})
    assert statuses(BatteryCheck(), fs) == Status.FAIL


def test_battery_cell_estimate_without_param():
    r = BatteryCheck().run(make_ctx({"BAT": bat(step(16.6, 13.6, at=200))}))  # 4S: limit 14.0 V
    assert r.status == Status.WARN and r.metrics["cells_estimated"][0] == 4


def test_battery_without_current_sensor_is_still_judged_on_voltage():
    """ArduPilot leaves Curr and CurrTot blank when only voltage is measured."""
    def volts_only(volt):
        return bat(volt).assign(Curr=np.nan, CurrTot=np.nan)

    p = {"BATT_LOW_VOLT": 14}
    ok = BatteryCheck().run(make_ctx({"BAT": volts_only(const(16.0))}, params=p))
    assert ok.status == Status.PASS
    assert set(ok.metrics) == {"start_v", "min_v"}  # nothing measured, so no current or mAh
    low = BatteryCheck().run(make_ctx({"BAT": volts_only(step(16, 13.5, at=200))}, params=p))
    assert low.status == Status.WARN and "13.5 V" in low.finding


def test_battery_skips_blank_current_samples():
    b = bat()
    b.loc[b.index[[0, -1]], ["Curr", "CurrTot"]] = np.nan
    r = BatteryCheck().run(make_ctx({"BAT": b}, params={"BATT_LOW_VOLT": 14}))
    assert r.metrics["max_current"][0] == 15 and r.metrics["used_mah"][0] == pytest.approx(1200, abs=2)


def test_battery_not_logged_when_no_monitor():
    assert statuses(BatteryCheck(), make_ctx({"BAT": bat(const(0))})) == Status.NOT_LOGGED


# ---------------------------------------------------------------- readings next to their limits
@pytest.mark.parametrize("value, nd, limit, text", [
    (10.1, 1, 10.5, "10.1"), (13.96, 1, 14, "13.96"), (29.7, 0, 30, "29.7"), (30.2, 0, 30, "30.2"), (2.0, 1, 2, "2.0"),
    (0.004, 2, 0.8, "under 0.01"), (0.0, 2, 0.8, "0.00"), (0.3, 0, 10, "under 1")])
def test_rounding_never_moves_a_reading_onto_its_limit(value, nd, limit, text):
    assert shown(value, nd, limit) == text


def test_ardupilot_height_variance_warns_but_never_fails():
    high = step(0.1, 2, at=50, until=60)
    r = EkfCheck().run(make_ctx({"XKF4": xkf4(sh=high)}))
    assert r.status == Status.WARN and "Height variance above 0.8" in r.finding
    both = EkfCheck().run(make_ctx({"XKF4": xkf4(sv=high, sh=high)}))
    assert both.status == Status.WARN  # velocity alone doesn't fail, and height isn't counted


def test_passes_explain_brief_readings_past_their_limit():
    r = BatteryCheck().run(make_ctx({"BAT": bat(step(16, 13.1, at=100, until=101))}, params={"BATT_LOW_VOLT": 14}))
    assert r.status == Status.PASS and "brief dips to 13.1 V (never under 14.0 V for 2 s or longer)" in r.finding
    r = EkfCheck().run(make_ctx({"XKF4": xkf4(sm=step(0.1, 1.15, at=50, until=50.2))}))
    assert r.status == Status.PASS and "brief peaks of up to 1.15 (never above 0.8 for 0.5 s or longer)" in r.finding
    r = GpsCheck().run(make_ctx({"GPS": gps(nsats=step(18, 0, at=100, until=102))}))
    assert r.status == Status.PASS and "satellites briefly dropped to 0 (never below 12 for 5 s or longer)" in r.finding
    att = series(T, DesRoll=const(0), Roll=step(0, 37, at=100, until=100.3), DesPitch=const(0), Pitch=const(0))
    r = AttitudeCheck().run(make_ctx({"ATT": att}))
    assert r.status == Status.PASS and "brief errors of up to 37° (never over 10° for 1 s or longer)" in r.finding


# ---------------------------------------------------------------- registry
def test_registry_isolates_errors_and_sorts():
    class Boom(VibrationCheck):
        id, title = "boom", "Boom"

        def run(self, ctx):
            raise RuntimeError("bad log")

    ctx = make_ctx({"VIBE": vibe(noise(12, 1)), "GPS": gps(nsats=step(18, 8, at=100, until=120))})
    results = run_all(ctx, checks=[VibrationCheck(), GpsCheck(), Boom(), BatteryCheck()])
    by_id = {r.id: r.status for r in results}
    assert by_id == {"vibration": Status.PASS, "gps": Status.WARN, "boom": Status.ERROR,
                     "battery": Status.NOT_LOGGED}
    assert [r.id for r in results] == ["boom", "gps", "battery", "vibration"]
