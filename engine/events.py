"""Event timeline: errors, failsafes, mode changes, events and firmware messages on one time axis."""
from __future__ import annotations

from engine.errcodes import describe_err
from engine.models import Event, LogData

COPTER_MODES = {
    0: "Stabilize", 1: "Acro", 2: "AltHold", 3: "Auto", 4: "Guided", 5: "Loiter", 6: "RTL",
    7: "Circle", 9: "Land", 11: "Drift", 13: "Sport", 14: "Flip", 15: "AutoTune", 16: "PosHold",
    17: "Brake", 18: "Throw", 19: "Avoid ADSB", 20: "Guided NoGPS", 21: "Smart RTL",
    22: "FlowHold", 23: "Follow", 24: "ZigZag", 25: "SystemID", 26: "Autorotate", 27: "Auto RTL",
    28: "Turtle",
}
# PX4 vehicle_status.nav_state
PX4_MODES = {
    0: "Manual", 1: "Altitude", 2: "Position", 3: "Mission", 4: "Hold", 5: "Return",
    10: "Acro", 12: "Descend", 13: "Termination", 14: "Offboard", 15: "Stabilized",
    17: "Takeoff", 18: "Land", 19: "Follow Me", 20: "Precision Land", 21: "Orbit", 22: "VTOL Takeoff",
}
# DJI FlightMode
DJI_MODES = {
    0: "Manual", 1: "Attitude (no GPS)", 2: "Attitude course lock", 3: "Attitude hover", 4: "Hover", 5: "GPS brake",
    6: "GPS", 7: "Course lock", 8: "Home lock", 9: "Point of interest", 10: "Assisted takeoff", 11: "Auto takeoff",
    12: "Auto landing", 13: "Attitude landing", 14: "Waypoint", 15: "Return to home", 16: "Click and go", 17: "Joystick",
    18: "Wristband", 19: "Cinematic", 23: "Attitude (limited)", 24: "Draw", 25: "Follow me", 26: "ActiveTrack", 27: "TapFly",
    28: "Panorama", 29: "Farming", 30: "FPV", 31: "Sport", 32: "Beginner", 33: "Landing confirmation",
    35: "Terrain follow", 36: "Return to home (advanced)", 37: "Landing (advanced)", 38: "Tripod", 39: "Spotlight",
    41: "Motors starting", 43: "Gentle",
}
MODE_REASONS = {
    1: "pilot", 2: "ground station", 3: "radio failsafe", 4: "battery failsafe",
    5: "GCS failsafe", 6: "EKF failsafe", 7: "GPS glitch", 8: "mission end", 10: "fence breach",
}
FAILSAFE_REASONS = {3, 4, 5, 6, 7, 10}
EV_NAMES = {
    10: "Armed", 11: "Disarmed", 15: "Auto-armed", 17: "Landed (maybe)", 18: "Landed",
    25: "Home set", 28: "Took off",
    110: "Motors started", 111: "Motors stopped",
}


def mode_name(num: float, autopilot: str = "ArduPilot") -> str:
    table = {"PX4": PX4_MODES, "DJI": DJI_MODES}.get(autopilot, COPTER_MODES)
    return table.get(int(num), f"Mode {int(num)}")


def build_events(log: LogData) -> list[Event]:
    events: list[Event] = []
    err = log.tables.get("ERR")
    if err is not None and {"Subsys", "ECode"} <= set(err.columns):
        for t, s, c in zip(err["t"], err["Subsys"], err["ECode"]):
            text, sev = describe_err(int(s), int(c))
            kind = "failsafe" if "failsafe" in text.lower() else "error"
            events.append(Event(t=float(t), kind=kind, text=text, severity=sev))
    mode = log.tables.get("MODE")
    if mode is not None:
        col = "ModeNum" if "ModeNum" in mode.columns else "Mode"
        prev = None
        for _, row in mode.iterrows():
            num = int(row[col])
            if num == prev:
                continue
            prev = num
            rsn = int(row["Rsn"]) if "Rsn" in mode.columns else 0
            why = MODE_REASONS.get(rsn)
            text = f"Mode: {mode_name(num, log.meta.autopilot)}" + (f" ({why})" if why else "")
            events.append(Event(t=float(row["t"]), kind="mode", text=text,
                                severity="warn" if rsn in FAILSAFE_REASONS else "info"))
    ev = log.tables.get("EV")
    if ev is not None and "Id" in ev.columns:
        for t, i in zip(ev["t"], ev["Id"]):
            events.append(Event(t=float(t), kind="event", text=EV_NAMES.get(int(i), f"Event {int(i)}"),
                                severity="info"))
    for t, text in log.texts:
        sev = "warn" if text.startswith(("Emergency:", "Alert:", "Critical:", "Error:")) else "info"
        events.append(Event(t=t, kind="message", text=text[:200], severity=sev))
    events.sort(key=lambda e: e.t)
    return events
