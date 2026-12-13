"""ArduPilot ERR subsystem/code -> plain words and severity.

From ArduPilot's "Diagnosing problems using logs" subsystem table. Pairs not listed fall back to a
generic description at warn.
"""
from __future__ import annotations

from typing import Literal

Severity = Literal["info", "warn", "fail"]

SUBSYSTEMS: dict[int, str] = {
    1: "Main", 2: "Radio", 3: "Compass", 4: "Optical flow", 5: "Radio failsafe",
    6: "Battery failsafe", 7: "GPS failsafe", 8: "GCS failsafe", 9: "Fence", 10: "Flight mode",
    11: "GPS", 12: "Crash check", 13: "Flip", 14: "Autotune", 15: "Parachute",
    16: "EKF check", 17: "EKF failsafe", 18: "Barometer", 19: "CPU load watchdog",
    20: "ADSB failsafe", 21: "Terrain data", 22: "Navigation", 23: "Terrain failsafe",
    24: "EKF primary", 25: "Thrust loss check", 26: "Sensor failsafe", 27: "Leak failsafe",
    28: "Pilot input", 29: "Vibration failsafe",
    # Not ArduPilot: PX4 failsafes and failure-detector trips with no ArduPilot equivalent.
    100: "PX4 failsafe", 101: "PX4 failure detector",
}

# (subsystem, code) -> (text, severity). Code 0 on a failsafe subsystem means "cleared".
ERR_TABLE: dict[tuple[int, int], tuple[str, Severity]] = {
    (2, 0): ("Radio errors resolved", "info"),
    (2, 2): ("Radio: no receiver updates for 2 s (late frame)", "warn"),
    (3, 0): ("Compass errors resolved", "info"),
    (3, 1): ("Compass failed to initialise", "warn"),
    (3, 4): ("Compass unhealthy", "warn"),
    (5, 0): ("Radio failsafe cleared", "info"),
    (5, 1): ("Radio failsafe triggered", "fail"),
    (6, 0): ("Battery failsafe cleared", "info"),
    (6, 1): ("Battery failsafe triggered", "fail"),
    (8, 0): ("GCS failsafe cleared", "info"),
    (8, 1): ("GCS failsafe triggered", "fail"),
    (9, 0): ("Fence breach cleared", "info"),
    (11, 0): ("GPS glitch cleared", "info"),
    (11, 2): ("GPS glitch", "fail"),
    (12, 1): ("Crash detected, motors disarmed", "fail"),
    (12, 2): ("Loss of control detected", "fail"),
    (16, 0): ("EKF variance cleared", "info"),
    (16, 2): ("EKF bad variance", "fail"),
    (17, 0): ("EKF failsafe cleared", "info"),
    (17, 1): ("EKF failsafe triggered", "fail"),
    (24, 0): ("EKF switched to core 1", "warn"),
    (24, 1): ("EKF switched to core 2", "warn"),
    (24, 2): ("EKF switched to core 3", "warn"),
    (25, 0): ("Thrust restored", "info"),
    (25, 1): ("Thrust loss detected", "fail"),
    (29, 0): ("Vibration compensation deactivated", "info"),
    (29, 1): ("Vibration failsafe: high-vibration compensation activated", "fail"),
    (100, 0): ("Failsafe cleared", "info"),
    (100, 1): ("Failsafe action triggered", "fail"),
    (100, 2): ("Geofence breached", "fail"),
    (100, 3): ("Mission failure", "fail"),
    (100, 4): ("Navigator failure", "fail"),
    (100, 5): ("Wind limit exceeded", "warn"),
    (100, 6): ("Flight time limit exceeded", "warn"),
    (101, 16): ("ESCs failed to arm", "fail"),
    (101, 64): ("Imbalanced propeller detected", "warn"),
    (101, 128): ("Motor failure detected", "fail"),
}

FAIL_SUBSYSTEMS = {5, 6, 8, 12, 25, 29}


def describe_err(subsys: int, code: int) -> tuple[str, Severity]:
    if (subsys, code) in ERR_TABLE:
        return ERR_TABLE[(subsys, code)]
    name = SUBSYSTEMS.get(subsys, f"Subsystem {subsys}")
    if code == 0:
        return f"{name}: error cleared", "info"
    return f"{name}: error code {code}", "warn"
