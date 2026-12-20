"""Synthetic PX4 multicopter flight logs (.ulg) with known faults, mirroring tests/synth.py.

    make_px4_flight("healthy.ulg")
    make_px4_flight("vib.ulg", faults={"vibration"})

A healthy quad flight on PX4 1.14: arm at 5 s, take off at 8 s, climb to 20 m, fly a slow line,
land, disarm 8 s before the end. Topics and rates follow PX4's default logging profile closely
enough for the checks (vehicle_imu_status at 1 Hz, attitude at 10 Hz, ...).
"""
from __future__ import annotations

import math

import numpy as np

from tests.ulogw import ULogWriter

PX4_FAULTS = {
    "vibration", "vibration_severe", "ekf", "gps_low_sats", "brownout", "motor_failure",
    "motor_imbalance", "battery_low", "radio_failsafe", "old_firmware", "no_gps",
    "ground_test", "no_rc", "cell_count_wrong",
}

PX4_EXPECTED: dict[str, dict[str, str]] = {
    "healthy": {},
    "vibration": {"vibration": "warn"},
    "vibration_severe": {"vibration": "fail"},
    "ekf": {"ekf": "fail"},
    "gps_low_sats": {"gps": "warn"},
    "brownout": {"power": "fail"},
    "motor_failure": {"motors": "fail", "attitude": "fail", "failsafes": "fail"},
    "motor_imbalance": {"motors": "warn"},
    "battery_low": {"battery": "fail", "failsafes": "fail"},
    "radio_failsafe": {"failsafes": "fail"},
    "no_rc": {},  # flown on a joystick: "RC lost" from the first sample is a state, not a failsafe
    "cell_count_wrong": {"battery": "warn"},  # 4S pack, BAT1_N_CELLS set to 6
    "old_firmware": {},  # vibration level not judged before 1.13, everything else passes
    "no_gps": {"gps": "not_logged"},  # indoor flight: no GPS topic, NaN velocity/position test ratios
    "ground_test": {"attitude": "not_logged", "motors": "not_logged"},  # armed, never took off, props off
}

US = 1_000_000


def _version(major: int, minor: int, patch: int) -> int:
    return (major << 24) | (minor << 16) | (patch << 8) | 0xFF


def _q(roll_deg: float, pitch_deg: float) -> list[float]:
    r, p = math.radians(roll_deg) / 2, math.radians(pitch_deg) / 2
    return [math.cos(r) * math.cos(p), math.sin(r) * math.cos(p), math.cos(r) * math.sin(p),
            -math.sin(r) * math.sin(p)]


def _define(w: ULogWriter) -> None:
    w.topic("vehicle_status", [("uint8_t", "arming_state"), ("uint8_t", "nav_state"),
                               ("uint8_t", "vehicle_type"), ("bool", "is_vtol"), ("bool", "failsafe")])
    w.topic("vehicle_land_detected", [("bool", "landed")])
    w.topic("vehicle_local_position", [("float", "z"), ("float", "vz")])
    w.topic("vehicle_attitude", [("float", "q[4]")])
    w.topic("vehicle_attitude_setpoint", [("float", "q_d[4]")])
    w.topic("vehicle_imu_status", [("uint32_t", "accel_clipping[3]"), ("float", "accel_vibration_metric")])
    w.topic("estimator_status", [("float", "vel_test_ratio"), ("float", "pos_test_ratio"),
                                 ("float", "hgt_test_ratio"), ("float", "mag_test_ratio"),
                                 ("uint32_t", "filter_fault_flags")])
    w.topic("vehicle_gps_position", [("double", "latitude_deg"), ("double", "longitude_deg"),
                                     ("uint64_t", "time_utc_usec"), ("float", "hdop"), ("float", "vel_m_s"),
                                     ("uint8_t", "fix_type"), ("uint8_t", "satellites_used")])
    w.topic("system_power", [("float", "voltage5v_v")])
    w.topic("battery_status", [("float", "voltage_v"), ("float", "current_a"), ("float", "discharged_mah"),
                               ("uint8_t", "cell_count"), ("bool", "connected"), ("uint8_t", "warning")])
    w.topic("actuator_motors", [("float", "control[12]")])
    w.topic("failsafe_flags", [("bool", "manual_control_signal_lost"), ("uint8_t", "battery_warning"),
                               ("bool", "fd_critical_failure"), ("bool", "fd_motor_failure")])


def make_px4_flight(path, faults: set[str] | None = None, *, duration: float = 300.0, rate: float = 10.0,
                    seed: int = 0) -> None:
    faults = set(faults or ())
    assert not faults - PX4_FAULTS, faults - PX4_FAULTS
    rng = np.random.default_rng(seed)
    w = ULogWriter()
    ver = (1, 12, 3) if "old_firmware" in faults else (1, 14, 3)
    w.info("sys_name", "char", "PX4")
    w.info("ver_hw", "char", "PX4_FMU_V6C")
    w.info("ver_sw_release", "uint32_t", _version(*ver))
    w.param("CA_ROTOR_COUNT", 4)
    w.param("BAT1_N_CELLS", 6 if "cell_count_wrong" in faults else 4)
    _define(w)

    arm_t, takeoff_t = 5.0, 8.0
    land_t, disarm_t = duration - 20, duration - 8
    fail_t = 150.0
    end_t = 150.0 if "brownout" in faults else duration
    crashed_t = fail_t + 4 if "motor_failure" in faults else None  # spins down from 20 m
    if crashed_t:
        land_t, disarm_t = crashed_t + 1, crashed_t + 3

    def armed_at(t):
        return arm_t <= t < disarm_t

    def alt_at(t):
        if "ground_test" in faults:
            return 0.0
        if t < takeoff_t or t > land_t + 12 or (crashed_t and t >= crashed_t):
            return 0.0
        if t < takeoff_t + 12:
            return 20.0 * (t - takeoff_t) / 12
        if t > land_t:
            return max(0.0, 20.0 * (1 - (t - land_t) / 12))
        return 20.0

    def landed_at(t):
        if "ground_test" in faults:
            return True
        if crashed_t and crashed_t <= t < crashed_t + 2:  # tumbling: the land detector needs stillness
            return False
        return alt_at(t) < 0.3 and not (takeoff_t <= t <= takeoff_t + 1)

    w.log(6, int(arm_t * US), "[commander] Armed by RC")
    t = 0.0
    step = 1.0 / rate
    clip = 0
    mah = 0.0
    while t < end_t:
        ts = int(t * US) + 1
        tick = round(t * rate)
        armed, alt = armed_at(t), alt_at(t)
        flying = armed and alt > 0.5
        # attitude: gentle stick inputs, tracked closely
        des_r = 3 * math.sin(t / 7) if flying else 0.0
        des_p = 2 * math.sin(t / 11) if flying else 0.0
        roll, pitch = des_r + rng.normal(0, 0.4), des_p + rng.normal(0, 0.4)
        if crashed_t and fail_t <= t < crashed_t:
            roll = des_r + 70 * (t - fail_t) / (crashed_t - fail_t)
        w.data("vehicle_attitude", ts, q=_q(roll, pitch))
        w.data("vehicle_attitude_setpoint", ts, q_d=_q(des_r, des_p))
        w.data("vehicle_local_position", ts, z=-alt, vz=0.0)

        hover = 0.45 if flying else 0.0
        ctrl = [hover + rng.normal(0, 0.02) if flying else float("nan") for _ in range(4)]
        if flying and "motor_imbalance" in faults:
            ctrl[1] *= 1.4  # well past the 25% PX4 imbalance limit
        if flying and "motor_failure" in faults and t >= fail_t:
            ctrl[0] = 1.0
        if not armed:
            ctrl = [float("nan")] * 4
        w.data("actuator_motors", ts, control=ctrl + [float("nan")] * 8)

        if tick % 2 == 0:  # 5 Hz
            k = 0.2 + 0.05 * rng.random()
            sv = sp = k
            if "ekf" in faults and fail_t <= t < fail_t + 6:
                sv, sp = 1.4, 1.3
            if "no_gps" in faults:
                sv = sp = float("nan")
            w.data("estimator_status", ts, vel_test_ratio=sv, pos_test_ratio=sp, hgt_test_ratio=0.15,
                   mag_test_ratio=0.1)
            sats = 5 if ("gps_low_sats" in faults and 100 <= t < 130) else 17  # under EKF2_REQ_NSATS (6)
            if "no_gps" not in faults:
                w.data("vehicle_gps_position", ts, latitude_deg=12.97 + 2e-6 * max(0.0, t - 20) * (alt > 0),
                       longitude_deg=77.59, time_utc_usec=int((1_797_000_000 + t) * US), hdop=0.7,
                       vel_m_s=2.0 if flying else 0.0, fix_type=3, satellites_used=sats)
            if "ground_test" in faults:
                amps = 0.0  # props off, current sensor not set up
            elif armed:
                amps = 18.0 if flying else 1.0
                mah += amps * 0.2 / 3.6
            else:
                amps = 0.5
            v = 16.6 - (1.4 if flying else 0.0) - 0.002 * max(0.0, t - arm_t)
            warn = 0
            if "battery_low" in faults and t >= 200:
                v, warn = 13.2, 2
            w.data("battery_status", ts, voltage_v=v, current_a=amps, discharged_mah=mah, cell_count=4,
                   connected=True, warning=warn)
        if tick % int(rate) == 0:  # 1 Hz
            vib = 1.5 + 0.3 * rng.random()
            if flying and "vibration" in faults and 100 <= t < 140:
                vib = 6.5
            if flying and "vibration_severe" in faults and 100 <= t < 140:
                vib = 12.0
            for imu in (0, 1):
                w.data("vehicle_imu_status", ts, multi_id=imu, accel_clipping=[clip, 0, 0],
                       accel_vibration_metric=vib * (1.0 if imu == 0 else 0.9))
            w.data("system_power", ts, voltage5v_v=5.1 + rng.normal(0, 0.01))
            w.data("vehicle_land_detected", ts, landed=landed_at(t))
            rc_lost = "radio_failsafe" in faults and 160 <= t < 170
            nav = 5 if rc_lost else 2
            w.data("vehicle_status", ts, arming_state=2 if armed else 1, nav_state=nav, vehicle_type=1,
                   is_vtol=False, failsafe=rc_lost)
            w.data("failsafe_flags", ts, manual_control_signal_lost=rc_lost or "no_rc" in faults,
                   battery_warning=2 if ("battery_low" in faults and t >= 200) else 0,
                   fd_critical_failure=bool(crashed_t and t >= fail_t + 1),
                   fd_motor_failure=False)
        t = round(t + step, 6)
    w.save(path)
