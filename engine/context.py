"""When the drone was armed, flying and steady, plus the motor-to-channel map."""
from __future__ import annotations

import re

import numpy as np

from engine import windows as W
from engine.models import FlightContext, LogData, Window
from engine.thresholds import Thresholds

EV_ARMED, EV_DISARMED = 10, 11


class NoFlight(Exception):
    """The log shows arming information, but the drone was never armed."""


def _arm_transitions(log: LogData) -> list[tuple[float, bool]] | None:
    """(time, armed) state changes from ARM and EV messages, or None if the log has neither."""
    marks: list[tuple[float, bool]] = []
    arm = log.tables.get("ARM")
    if arm is not None and "ArmState" in arm.columns:
        marks += [(float(t), bool(s)) for t, s in zip(arm["t"], arm["ArmState"])]
    ev = log.tables.get("EV")
    if ev is not None and "Id" in ev.columns:
        for t, i in zip(ev["t"], ev["Id"]):
            if int(i) == EV_ARMED:
                marks.append((float(t), True))
            elif int(i) == EV_DISARMED:
                marks.append((float(t), False))
    if not marks:
        return None
    marks.sort()
    out: list[tuple[float, bool]] = []
    for t, s in marks:  # drop repeats of the same state
        if not out or out[-1][1] != s:
            out.append((t, s))
    return out


def armed_windows(log: LogData) -> tuple[list[Window], bool, bool]:
    """(windows, ended_armed, inferred). `inferred` = no arming info, whole log assumed."""
    end = log.meta.duration_s
    trans = _arm_transitions(log)
    if trans is None:
        return [(0.0, end)], False, True
    wins: list[Window] = []
    # ArduPilot logging often starts at arming, so the first recorded change can be a disarm.
    # The ARM tables made for PX4 and DJI start with the real initial state.
    start = 0.0 if not trans[0][1] and log.meta.autopilot == "ArduPilot" else None
    for t, s in trans:
        if s and start is None:
            start = t
        elif not s and start is not None:
            if t > start:
                wins.append((start, t))
            start = None
    ended_armed = start is not None
    if ended_armed and end > start:
        wins.append((start, end))
    return wins, ended_armed, False


def flying_windows(log: LogData, armed: list[Window], cfg: Thresholds) -> list[Window]:
    land = log.tables.get("LAND")  # the drone's own land detector (PX4, DJI)
    if land is not None and "Landed" in land.columns:
        up = W.where(land["t"], land["Landed"] < 0.5, min_duration=cfg.value("context.flying_min_s"))
        if up and land["Landed"].iloc[-1] < 0.5:  # still flying when the log ends
            up[-1] = (up[-1][0], log.meta.duration_s)
        return W.shrink(W.intersect(up, armed), cfg.value("context.trim_s"))
    ctun = log.tables.get("CTUN")
    if ctun is None or "Alt" not in ctun.columns or ctun["Alt"].isna().all():
        return W.shrink(armed, cfg.value("context.trim_s"))
    above = W.where(ctun["t"], ctun["Alt"] > cfg.value("context.flying_alt_m"),
                    min_duration=cfg.value("context.flying_min_s"))
    return W.shrink(W.intersect(above, armed), cfg.value("context.trim_s"))


def steady_windows(log: LogData, flying: list[Window], cfg: Thresholds) -> list[Window]:
    att = log.tables.get("ATT")
    if att is None or not {"DesRoll", "DesPitch"} <= set(att.columns):
        return []
    lim = cfg.value("context.steady_deg")
    calm = (np.abs(att["DesRoll"]) < lim) & (np.abs(att["DesPitch"]) < lim)
    steady = W.where(att["t"], calm, min_duration=cfg.value("context.steady_min_s"))
    return [w for w in W.intersect(steady, flying) if w[1] - w[0] >= cfg.value("context.steady_min_s")]


def motor_channels(params: dict[str, float]) -> dict[int, int]:
    """SERVOn_FUNCTION 33..40 = motor 1..8 on output channel n."""
    out: dict[int, int] = {}
    for n in range(1, 33):
        f = params.get(f"SERVO{n}_FUNCTION")
        if f is not None and 33 <= int(f) <= 40:
            out[int(f) - 32] = n
    return dict(sorted(out.items()))


def build_context(log: LogData, cfg: Thresholds) -> FlightContext:
    cfg = cfg.for_autopilot(log.meta.autopilot)
    armed, ended_armed, inferred = armed_windows(log)
    if not armed:
        raise NoFlight()
    notes = []
    if inferred:
        notes.append("No arming information in the log; the whole log was treated as armed.")
    if log.meta.autopilot == "PX4":
        if log.meta.firmware == "unknown":
            notes.append("PX4 version not found in the log; vibration levels were not judged.")
        elif not log.meta.firmware_ok:
            notes.append(f"PX4 {log.meta.firmware} is older than 1.13: its vibration metric uses other "
                         "units, so vibration levels were not judged.")
            m = re.match(r"v?(\d+)\.(\d+)", log.meta.firmware)
            if m and (int(m[1]), int(m[2])) < (1, 10):
                notes.append("Checks are tuned on PX4 1.10 and newer. On older logs they raised noticeably more "
                             "false alarms in testing, so treat failures as leads to check, not verdicts.")
    elif not log.meta.firmware_ok:
        notes.append(f"Firmware {log.meta.firmware} is older than Copter 4.0; checks may be less accurate.")
    flying = flying_windows(log, armed, cfg)
    if log.meta.autopilot == "DJI" and ended_armed and log.tables["LAND"]["Landed"].iloc[-1] < 0.5:
        notes.append(f"The log stops while the drone was still in the air, {log.tables['CTUN']['Alt'].iloc[-1]:.0f} m above "
                     "takeoff. The app may have closed or lost its link to the drone, so the end of the flight wasn't checked.")
    return FlightContext(
        log=log,
        cfg=cfg,
        armed=armed,
        flying=flying,
        steady=steady_windows(log, flying, cfg),
        motor_channels=log.motor_map if log.motor_map is not None else motor_channels(log.params),
        ended_armed=ended_armed,
        notes=notes,
    )
