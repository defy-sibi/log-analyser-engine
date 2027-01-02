"""PX4 ULog (.ulg) -> LogData.

The checks were written against ArduPilot's message names, so this module translates the PX4
topics they need into the same table shapes (VIBE, GPS, XKF4, ATT, RCOU, BAT, ...). Where PX4
measures something differently, the PX4 values are kept and the thresholds switch to PX4 ones
(see `px4:` entries in thresholds.yaml). `LogData.labels` carries the real PX4 names for charts.

Firmware differences handled: lat/lon as degrees (1.15+) or 1e-7 ints, vehicle_gnss (newest) vs
vehicle_gps_position, actuator_motors (1.13+, normalised) vs actuator_outputs (PWM), failsafe_flags
(1.14+) vs flags on vehicle_status, attitude setpoint as q_d or roll_body/pitch_body.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from engine.clean import (
    GAP_S,
    believable_start,
    believable_times,
    damage_note,
    readable_settings,
    settings_note,
)
from engine.models import LogData, LogMeta

ULOG_MAGIC = b"ULog\x01\x12\x35"

TOPICS = [
    "vehicle_status", "vehicle_land_detected", "vehicle_local_position", "vehicle_attitude",
    "vehicle_attitude_setpoint", "vehicle_imu_status", "estimator_status", "vehicle_gnss",
    "vehicle_gps_position", "sensor_gps", "system_power", "battery_status", "actuator_motors",
    "actuator_outputs", "failsafe_flags", "failure_detector_status",
]
ARMED = 2  # vehicle_status.arming_state
VTYPE = {1: "multicopter", 2: "fixed-wing", 3: "rover", 4: "airship"}

LABELS = {
    "VIBE": "vehicle_imu_status", "VIBE.Vibe": "Vibration level (vehicle_imu_status)",
    "GPS": "vehicle_gps_position", "GPS.NSats": "Satellites used", "GPS.HDop": "HDOP",
    "XKF4": "estimator_status", "XKF4.SV": "Velocity test ratio", "XKF4.SP": "Position test ratio",
    "XKF4.SH": "Height test ratio", "XKF4.SM": "Heading/mag test ratio",
    "POWR": "system_power", "POWR.Vcc": "5 V rail (system_power)",
    "CTUN": "vehicle_local_position", "CTUN.Alt": "Height above arming point",
    "ATT": "vehicle_attitude", "ATT.Roll": "Roll", "ATT.DesRoll": "Roll setpoint",
    "ATT.Pitch": "Pitch", "ATT.DesPitch": "Pitch setpoint",
    "RCOU": "actuator_motors/actuator_outputs",
    "BAT": "battery_status", "BAT.Volt": "Battery voltage", "BAT.Curr": "Battery current",
}


def is_ulog(head: bytes) -> bool:
    return head[:7] == ULOG_MAGIC


# --------------------------------------------------------------------------- helpers


class _Log:
    """Thin accessor over pyulog: datasets by topic, times in seconds from log start."""

    def __init__(self, ulog):
        self.u = ulog
        self.t0 = ulog.start_timestamp
        self.end = ulog.last_timestamp
        self.damaged = 0
        self._drop_garbled(ulog.data_list)
        self.by_name: dict[str, list] = {}
        for d in ulog.data_list:
            self.by_name.setdefault(d.name, []).append(d)
        for v in self.by_name.values():
            v.sort(key=lambda d: d.multi_id)

    def _drop_garbled(self, data_list) -> None:
        """Leave out rows with an impossible time, then fix the log's start and end if they came from one."""
        times = {i: d.data["timestamp"].astype(np.float64) / 1e6 for i, d in enumerate(data_list)
                 if len(d.data.get("timestamp", ()))}
        good = believable_times(times)
        seen = [times[i][ok] for i, ok in good.items() if ok.any()]
        if not seen:
            return
        first, last = min(float(t.min()) for t in seen) * 1e6, max(float(t.max()) for t in seen) * 1e6
        if abs(first - self.t0) > GAP_S * 1e6:  # the start time in the header is garbled
            self.t0 = first
        for i, ok in good.items():
            # A topic that rarely changes can open with its last value from long before logging started.
            ok[0] |= 0 <= times[i][0] * 1e6 < self.t0
            if not ok.all():
                self.damaged += int((~ok).sum())
                data_list[i].data = {k: v[ok] for k, v in data_list[i].data.items()}
        if self.damaged:
            self.end = last

    def ds(self, name: str, multi_id: int | None = 0):
        for d in self.by_name.get(name, []):
            if multi_id is None or d.multi_id == multi_id:
                if len(d.data.get("timestamp", ())):
                    return d
        return None

    def all(self, name: str) -> list:
        return [d for d in self.by_name.get(name, []) if len(d.data.get("timestamp", ()))]

    def t(self, d) -> np.ndarray:
        return (d.data["timestamp"].astype(np.float64) - self.t0) / 1e6


def _f(d, *names) -> np.ndarray | None:
    """First field that exists, as float64."""
    for n in names:
        if n in d.data:
            return d.data[n].astype(np.float64)
    return None


def _hold(t_src: np.ndarray, v_src: np.ndarray, t_dst: np.ndarray, max_age: float = 1.0) -> np.ndarray:
    """Zero-order hold: latest source value at each destination time; NaN if older than max_age."""
    idx = np.searchsorted(t_src, t_dst, side="right") - 1
    out = np.full(t_dst.shape, np.nan)
    ok = idx >= 0
    out[ok] = v_src[idx[ok]]
    stale = np.zeros_like(ok)
    stale[ok] = (t_dst[ok] - t_src[idx[ok]]) > max_age
    out[stale] = np.nan
    return out


def _euler_deg(w, x, y, z) -> tuple[np.ndarray, np.ndarray]:
    roll = np.degrees(np.arctan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y)))
    pitch = np.degrees(np.arcsin(np.clip(2 * (w * y - z * x), -1, 1)))
    return roll, pitch


def _edges(t: np.ndarray, flag: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Times where a boolean series turns on, and where it turns off."""
    flag = np.asarray(flag, bool)
    if flag.size == 0:
        return np.array([]), np.array([])
    prev = np.concatenate([[False], flag[:-1]])
    return t[flag & ~prev], t[~flag & prev]


def _version(info: dict) -> tuple[str, tuple[int, int, int]]:
    v = info.get("ver_sw_release")
    if not v:
        return "unknown", (0, 0, 0)
    v = int(v)
    major, minor, patch, kind = (v >> 24) & 0xFF, (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF
    text = f"{major}.{minor}.{patch}" + ("" if kind == 0xFF else "-dev" if kind == 0 else "-rc")
    return text, (major, minor, patch)


# --------------------------------------------------------------------------- tables


def _armed(L: _Log) -> tuple[pd.DataFrame | None, np.ndarray, np.ndarray]:
    vs = L.ds("vehicle_status")
    if vs is None or "arming_state" not in vs.data:
        return None, np.array([]), np.array([], bool)
    t = L.t(vs)
    armed = vs.data["arming_state"] == ARMED
    keep = np.concatenate([[True], armed[1:] != armed[:-1]])
    return pd.DataFrame({"t": t[keep], "ArmState": armed[keep].astype(float)}), t, armed


def _armed_at(t_arm: np.ndarray, armed: np.ndarray, t: np.ndarray) -> np.ndarray:
    if t_arm.size == 0:
        return np.ones(t.shape, bool)
    return _hold(t_arm, armed.astype(float), t, max_age=np.inf) == 1


def _vibe(L: _Log, new_units: bool) -> pd.DataFrame | None:
    frames = []
    for d in L.all("vehicle_imu_status"):
        cols = {"t": L.t(d), "IMU": float(d.multi_id)}
        clip = [d.data[f"accel_clipping[{i}]"] for i in range(3) if f"accel_clipping[{i}]" in d.data]
        if clip:
            cols["Clip"] = np.sum(np.vstack(clip).astype(np.float64), axis=0)
        # Before PX4 1.13 the metric was in m/s, not m/s/s, so its level is not judged.
        if new_units and "accel_vibration_metric" in d.data:
            cols["Vibe"] = d.data["accel_vibration_metric"].astype(np.float64)
        if len(cols) > 2:
            frames.append(pd.DataFrame(cols))
    return pd.concat(frames, ignore_index=True) if frames else None


def _gps(L: _Log) -> pd.DataFrame | None:
    d = L.ds("vehicle_gnss")
    if d is not None:
        def g(*names):
            return _f(d, *[f"receiver.{n}" for n in names])
        lat, lon = g("latitude"), g("longitude")
        sats, hdop, fix, spd, utc = (g("satellites_used"), g("hdop"), g("fix_type"), g("ground_speed"),
                                     g("time_utc_usec"))
    else:
        d = L.ds("vehicle_gps_position") or L.ds("sensor_gps")
        if d is None:
            return None
        lat, lon = _f(d, "latitude_deg"), _f(d, "longitude_deg")
        if lat is None and "lat" in d.data:
            lat, lon = d.data["lat"] / 1e7, d.data["lon"] / 1e7
        sats, hdop, fix, spd, utc = (_f(d, "satellites_used"), _f(d, "hdop"), _f(d, "fix_type"),
                                     _f(d, "vel_m_s"), _f(d, "time_utc_usec"))
    cols = {"t": L.t(d), "I": 0.0}
    for name, v in (("Lat", lat), ("Lng", lon), ("NSats", sats), ("HDop", hdop), ("Status", fix),
                    ("Spd", spd), ("UtcUS", utc)):
        if v is not None:
            cols[name] = v
    return pd.DataFrame(cols)


def _ekf(L: _Log) -> pd.DataFrame | None:
    frames = []
    for d in L.all("estimator_status"):
        cols = {"t": L.t(d), "C": float(d.multi_id)}
        for ours, theirs in (("SV", "vel_test_ratio"), ("SP", "pos_test_ratio"), ("SH", "hgt_test_ratio"),
                             ("SM", ("mag_test_ratio", "hdg_test_ratio"))):
            v = _f(d, *((theirs,) if isinstance(theirs, str) else theirs))
            if v is not None:
                cols[ours] = v
        if "filter_fault_flags" in d.data:
            cols["Faults"] = d.data["filter_fault_flags"].astype(np.float64)
        if len(cols) > 2:
            frames.append(pd.DataFrame(cols))
    return pd.concat(frames, ignore_index=True) if frames else None


def _attitude(L: _Log) -> pd.DataFrame | None:
    a = L.ds("vehicle_attitude")
    if a is None or "q[0]" not in a.data:
        return None
    t = L.t(a)
    q = [a.data[f"q[{i}]"].astype(np.float64) for i in range(4)]
    roll, pitch = _euler_deg(*q)
    df = pd.DataFrame({"t": t, "Roll": roll, "Pitch": pitch})
    sp = L.ds("vehicle_attitude_setpoint")
    if sp is not None:
        ts = L.t(sp)
        if "q_d[0]" in sp.data:
            qd = [sp.data[f"q_d[{i}]"].astype(np.float64) for i in range(4)]
            droll, dpitch = _euler_deg(*qd)
        elif "roll_body" in sp.data:
            droll, dpitch = np.degrees(sp.data["roll_body"]), np.degrees(sp.data["pitch_body"])
        else:
            return df
        df["DesRoll"] = _hold(ts, droll, t, max_age=0.5)
        df["DesPitch"] = _hold(ts, dpitch, t, max_age=0.5)
    return df


def _altitude(L: _Log, t_arm: np.ndarray, armed: np.ndarray) -> pd.DataFrame | None:
    d = L.ds("vehicle_local_position")
    if d is None or "z" not in d.data:
        return None
    t, up = L.t(d), -d.data["z"].astype(np.float64)
    ref = up[0]
    on = np.flatnonzero(armed)
    if on.size:  # height above where it was first armed
        first = t_arm[on[0]]
        i = min(int(np.searchsorted(t, first)), len(up) - 1)
        ref = up[i]
    return pd.DataFrame({"t": t, "Alt": up - ref})


def _motors(L: _Log, params: dict[str, float]) -> tuple[pd.DataFrame | None, dict[int, int] | None]:
    """RCOU in a 1000-2000 scale. actuator_motors (0..1) states the motor order; PWM outputs don't."""
    am = L.ds("actuator_motors")
    if am is not None:
        n = int(params.get("CA_ROTOR_COUNT") or 0)
        cols, mapping = {"t": L.t(am)}, {}
        for i in range(12):
            key = f"control[{i}]"
            if key not in am.data or (n and i >= n):
                continue
            v = am.data[key].astype(np.float64)
            if np.all(np.isnan(v)):
                continue
            cols[f"C{i + 1}"] = 1000 + 1000 * np.clip(np.nan_to_num(v, nan=0.0), 0, 1)
            mapping[i + 1] = i + 1
        if mapping:
            return pd.DataFrame(cols), mapping
    ao = L.ds("actuator_outputs")
    if ao is None:
        return None, None
    lo = next((params[p] for p in ("PWM_MAIN_MIN", "PWM_MIN") if params.get(p, 0) > 0), 1000.0)
    hi = next((params[p] for p in ("PWM_MAIN_MAX", "PWM_MAX") if params.get(p, 0) > 0), 2000.0)
    cols = {"t": L.t(ao)}
    for i in range(16):
        key = f"output[{i}]"
        if key in ao.data:
            pwm = ao.data[key].astype(np.float64)
            cols[f"C{i + 1}"] = 1000 + 1000 * np.clip((pwm - lo) / max(1.0, hi - lo), 0, 1.2)
    # PX4 mixers put a multicopter's motors on MAIN 1..N; N follows the airframe type. Later outputs are often
    # gimbals or payload servos, so guessing from "busy" outputs would count them as motors.
    n = _ROTORS.get(_mav_type(L, params), 0)
    if n and all(f"C{i}" in cols for i in range(1, n + 1)):
        return pd.DataFrame(cols), {i: i for i in range(1, n + 1)}
    return pd.DataFrame(cols), None  # motors found later from which outputs are busy in flight


_ROTORS = {2: 4, 3: 2, 13: 6, 14: 8, 15: 3}  # MAV_TYPE: quad, coaxial, hexa, octo, tri


def _mav_type(L: _Log, params: dict[str, float]) -> int:
    vs = L.ds("vehicle_status")
    for field in ("system_type", "vehicle_type_mav"):
        if vs is not None and field in vs.data and len(vs.data[field]):
            v = int(vs.data[field][0])
            if v in _ROTORS:
                return v
    return int(params.get("MAV_TYPE", 0) or 0)


def _battery(L: _Log) -> pd.DataFrame | None:
    frames = []
    for d in L.all("battery_status"):
        v = _f(d, "voltage_v", "voltage_filtered_v")
        if v is None:
            continue
        cols = {"t": L.t(d), "Inst": float(d.multi_id), "Volt": v}
        for ours, theirs in (("Curr", "current_a"), ("CurrTot", "discharged_mah"), ("Cells", "cell_count"),
                             ("Warn", "warning")):
            x = _f(d, theirs)
            if x is not None:
                cols[ours] = np.where(x == -1, np.nan, x) if ours in ("Curr", "CurrTot") else x  # -1: not measured
        df = pd.DataFrame(cols)
        if "connected" in d.data:
            df = df[d.data["connected"].astype(bool)]
        df = df[df["Volt"] > 0.5]
        if len(df):
            frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else None


def _errors(L: _Log, t_arm: np.ndarray, armed: np.ndarray, ekf: pd.DataFrame | None,
            bat: pd.DataFrame | None) -> pd.DataFrame | None:
    """PX4 failsafes and failure-detector trips as ERR rows (ArduPilot codes where they match).

    Only changes while armed count: PX4 sets e.g. "RC lost" on the bench with no radio on.
    """
    rows: list[tuple[float, int, int]] = []

    def add(t, flag, subsys, code, clear_code: int | None = 0, from_start_is_state: bool = False):
        flag = np.asarray(flag, bool)
        if from_start_is_state and flag.size and flag[0]:
            # Set from the first sample: no radio in use this flight (joystick, offboard, mission without RC),
            # so only a later loss after a link was seen counts.
            seen = np.flatnonzero(~flag)
            flag = np.zeros_like(flag) if seen.size == 0 else np.where(np.arange(flag.size) < seen[0], False, flag)
        on, off = _edges(t, flag)
        on = on[_armed_at(t_arm, armed, on)]
        rows.extend((float(x), subsys, code) for x in on)
        if clear_code is not None:
            off = off[_armed_at(t_arm, armed, off)]
            rows.extend((float(x), subsys, clear_code) for x in off)

    ff = L.ds("failsafe_flags")
    vs = L.ds("vehicle_status")
    if ff is not None:
        t = L.t(ff)
        for field, subsys, code in (
            ("manual_control_signal_lost", 5, 1), ("geofence_breached", 100, 2),
            ("mission_failure", 100, 3), ("navigator_failure", 100, 4), ("wind_limit_exceeded", 100, 5),
            ("flight_time_limit_exceeded", 100, 6), ("fd_critical_failure", 12, 2),
            ("fd_esc_arming_failure", 101, 16), ("fd_imbalanced_prop", 101, 64), ("fd_motor_failure", 101, 128),
        ):
            if field in ff.data:
                add(t, ff.data[field] > 0, subsys, code, None if subsys in (12, 101) else 0,
                    from_start_is_state=field == "manual_control_signal_lost")
        if "battery_warning" in ff.data:
            add(t, ff.data["battery_warning"] >= 2, 6, 1)
    elif vs is not None:
        t = L.t(vs)
        if "rc_signal_lost" in vs.data:
            add(t, vs.data["rc_signal_lost"] > 0, 5, 1, from_start_is_state=True)
        fd = L.ds("failure_detector_status")
        if fd is not None and "fd_roll" in fd.data:
            tf = L.t(fd)
            for field, subsys, code in (("fd_roll", 12, 2), ("fd_pitch", 12, 2), ("fd_alt", 12, 2),
                                        ("fd_ext", 12, 2), ("fd_arm_escs", 101, 16),
                                        ("fd_imbalanced_prop", 101, 64), ("fd_motor", 101, 128)):
                if field in fd.data:
                    add(tf, fd.data[field] > 0, subsys, code, None)
        elif "failure_detector_status" in vs.data:
            bits = vs.data["failure_detector_status"].astype(np.int64)
            add(t, (bits & 0x0F) > 0, 12, 2, None)  # roll, pitch, altitude, external
            for bit in (16, 64, 128):
                add(t, (bits & bit) > 0, 101, bit, None)
        if bat is not None and "Warn" in bat.columns:
            b = bat[bat["Inst"] == bat["Inst"].min()]
            add(b["t"].to_numpy(), b["Warn"].to_numpy() >= 2, 6, 1)

    # Any other failsafe PX4 acted on, when nothing more specific was logged within 3 s.
    if vs is not None and "failsafe" in vs.data:
        on, _ = _edges(L.t(vs), vs.data["failsafe"] > 0)
        for x in on[_armed_at(t_arm, armed, on)]:
            if not any(abs(x - r[0]) <= 3 and r[2] != 0 for r in rows):
                rows.append((float(x), 100, 1))

    if ekf is not None and "Faults" in ekf.columns:
        e = ekf[ekf["C"] == ekf["C"].min()]
        add(e["t"].to_numpy(), e["Faults"].to_numpy() > 0, 16, 2)

    if not rows:
        return None
    rows.sort()
    return pd.DataFrame(rows, columns=["t", "Subsys", "ECode"]).astype({"Subsys": float, "ECode": float})


def _modes(L: _Log) -> pd.DataFrame | None:
    vs = L.ds("vehicle_status")
    if vs is None or "nav_state" not in vs.data:
        return None
    t, n = L.t(vs), vs.data["nav_state"].astype(np.float64)
    keep = np.concatenate([[True], n[1:] != n[:-1]])
    return pd.DataFrame({"t": t[keep], "ModeNum": n[keep]})


def _landed(L: _Log) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
    d = L.ds("vehicle_land_detected")
    if d is None or "landed" not in d.data:
        return None, None
    t, landed = L.t(d), d.data["landed"].astype(bool)
    land = pd.DataFrame({"t": t, "Landed": landed.astype(float)})
    up, down = _edges(t, ~landed)
    ev = [(float(x), 28.0) for x in up] + [(float(x), 18.0) for x in down]
    return land, (pd.DataFrame(sorted(ev), columns=["t", "Id"]) if ev else None)


def _texts(L: _Log) -> list[tuple[float, str]]:
    out = []
    for m in L.u.logged_messages:
        level = m.log_level - 48 if m.log_level >= 48 else m.log_level  # stored as ASCII '0'..'7'
        if level > 6:  # skip debug
            continue
        prefix = {0: "Emergency: ", 1: "Alert: ", 2: "Critical: ", 3: "Error: ", 4: "Warning: "}.get(level, "")
        t = (m.timestamp - L.t0) / 1e6
        if -GAP_S <= t <= (L.end - L.t0) / 1e6 + GAP_S:  # otherwise its time is garbled
            out.append((t, prefix + m.message.strip()))
    return out


def _start_utc(gps: pd.DataFrame | None) -> datetime | None:
    if gps is not None and "UtcUS" in gps.columns:
        ok = gps[gps["UtcUS"] > 1e15]
        return believable_start((r for _, r in ok.iterrows()),
                                lambda r: datetime.fromtimestamp(r["UtcUS"] / 1e6 - r["t"], tz=UTC))
    return None


def _vehicle(L: _Log, params: dict[str, float]) -> str | None:
    """'multicopter', another PX4 vehicle kind, or None if the log doesn't say."""
    vs = L.ds("vehicle_status")
    if vs is not None:
        if "is_vtol" in vs.data and np.any(vs.data["is_vtol"] > 0):
            return "VTOL"
        if "vehicle_type" in vs.data:
            kinds = [VTYPE.get(int(k), "unknown") for k in np.unique(vs.data["vehicle_type"])]
            return "multicopter" if "multicopter" in kinds else kinds[0]
        if "is_rotary_wing" in vs.data:
            return "multicopter" if np.any(vs.data["is_rotary_wing"] > 0) else "fixed-wing"
    mav = int(params.get("MAV_TYPE", 0))
    if mav in (2, 3, 4, 13, 14, 15):
        return "multicopter"
    return None


# --------------------------------------------------------------------------- entry point


def parse_ulog(path: Path, on_progress: Callable[[int], None] | None = None) -> LogData:
    from pyulog import ULog  # noqa: PLC0415 - only needed for PX4 logs

    from engine.parse import ParseError  # noqa: PLC0415 - avoid a circular import

    try:
        u = ULog(str(path), message_name_filter_list=TOPICS, disable_str_exceptions=True)
    except Exception as e:  # noqa: BLE001 - any reader failure means the log is unreadable
        raise ParseError("PARSE_FAILED", str(e)) from e
    if on_progress:
        on_progress(60)
    L = _Log(u)
    if not L.by_name:
        raise ParseError("PARSE_FAILED", "no readable topics")
    info = u.msg_info_dict
    params, lost = readable_settings(u.initial_parameters.items())

    kind = _vehicle(L, params)
    if kind not in ("multicopter", None):
        raise ParseError("UNSUPPORTED_VEHICLE", f"PX4 {kind}")
    version, ver = _version(info)
    firmware_ok = ver[:2] >= (1, 13) or ver == (0, 0, 0)

    arm, t_arm, armed = _armed(L)
    gps = _gps(L)
    ekf = _ekf(L)
    bat = _battery(L)
    land, ev = _landed(L)
    motors, motor_map = _motors(L, params)
    sp = L.ds("system_power")
    powr = None
    if sp is not None and "voltage5v_v" in sp.data and np.nanmax(sp.data["voltage5v_v"]) > 1:
        powr = pd.DataFrame({"t": L.t(sp), "Vcc": sp.data["voltage5v_v"].astype(np.float64)})

    tables = {
        "ARM": arm, "VIBE": _vibe(L, firmware_ok and ver != (0, 0, 0)), "GPS": gps, "XKF4": ekf,
        "POWR": powr, "CTUN": _altitude(L, t_arm, armed), "ATT": _attitude(L), "RCOU": motors,
        "BAT": bat, "ERR": _errors(L, t_arm, armed, ekf, bat), "MODE": _modes(L), "LAND": land, "EV": ev,
    }
    tables = {k: v.sort_values("t", kind="stable").reset_index(drop=True)
              for k, v in tables.items() if v is not None and len(v)}
    if on_progress:
        on_progress(100)

    labels = dict(LABELS)
    src = "actuator_motors" if L.ds("actuator_motors") is not None else "actuator_outputs"
    for c in (motors.columns if motors is not None else []):
        if c != "t":
            n = int(c[1:])
            kind = "Motor" if motor_map and n in motor_map else "Output"
            labels[f"RCOU.{c}"] = f"{kind} {n} ({src}, scaled 1000-2000)"
    meta = LogMeta(
        vehicle="PX4 multicopter",
        firmware=version,
        firmware_ok=firmware_ok,
        board=info.get("ver_hw"),
        ekf_msg="XKF" if ekf is not None else None,
        start_utc=_start_utc(gps),
        duration_s=max(0.0, (L.end - L.t0) / 1e6),
        autopilot="PX4",
    )
    return LogData(meta=meta, tables=tables, params=params, texts=_texts(L), labels=labels,
                   motor_map=motor_map, unreadable_settings=lost, damaged=bool(u.file_corruption or L.damaged or lost),
                   notes=([damage_note(L.damaged)] if L.damaged else []) + ([settings_note(lost)] if lost else []))
