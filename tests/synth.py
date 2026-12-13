"""Synthetic ArduCopter 4.x flight logs with known faults, for golden and API tests.

    make_flight("healthy.bin")
    make_flight("vib.bin", faults={"vibration"})

A healthy flight: arm at 5 s, climb to 20 m, loiter, land, disarm 8 s before the end. Each fault
changes the signals the way a real failure would show in a log, and EXPECTED says which check
statuses an expert would give it.
"""
from __future__ import annotations

import math

import numpy as np

from tests.dflog import DataFlashWriter

FAULTS = {
    "vibration", "vibration_severe", "gps_glitch", "ekf", "brownout", "vcc_ripple",
    "motor_failure", "motor_imbalance", "battery_low", "radio_failsafe",
}

# Expected check statuses per scenario (unlisted checks: pass).
EXPECTED: dict[str, dict[str, str]] = {
    "healthy": {},
    "vibration": {"vibration": "warn"},
    "vibration_severe": {"vibration": "fail"},
    "gps_glitch": {"gps": "fail"},
    "ekf": {"ekf": "fail"},
    "brownout": {"power": "fail"},
    "vcc_ripple": {"power": "warn"},
    "motor_failure": {"motors": "fail", "attitude": "fail", "failsafes": "fail"},
    "motor_imbalance": {"motors": "warn"},
    "battery_low": {"battery": "fail", "failsafes": "fail"},
    "radio_failsafe": {"failsafes": "fail"},
}


def _define(w: DataFlashWriter) -> None:
    w.define("PARM", "QNff", "TimeUS,Name,Value,Default")
    w.define("MSG", "QZ", "TimeUS,Message")
    w.define("ARM", "QBIBB", "TimeUS,ArmState,ArmChecks,Forced,Method")
    w.define("EV", "QB", "TimeUS,Id")
    w.define("MODE", "QMBB", "TimeUS,Mode,ModeNum,Rsn")
    w.define("ERR", "QBB", "TimeUS,Subsys,ECode")
    w.define("VIBE", "QBfffI", "TimeUS,IMU,VibeX,VibeY,VibeZ,Clip")
    w.define("GPS", "QBBIHBcLLeffffB", "TimeUS,I,Status,GMS,GWk,NSats,HDop,Lat,Lng,Alt,Spd,GCrs,VZ,Yaw,U")
    w.define("XKF1", "QBccCfffffffcccf", "TimeUS,C,Roll,Pitch,Yaw,VN,VE,VD,dPD,PN,PE,PD,GX,GY,GZ,OH")
    w.define("XKF4", "QBcccccfffHBIHb", "TimeUS,C,SV,SP,SH,SM,SVT,errRP,OFN,OFE,FS,TS,SS,GPS,PI")
    w.define("AHR2", "QccCfLLffff", "TimeUS,Roll,Pitch,Yaw,Alt,Lat,Lng,Q1,Q2,Q3,Q4")
    w.define("POWR", "QffHHB", "TimeUS,Vcc,VServo,Flags,AccFlags,Safety")
    w.define("BAT", "QBfffffcfBBB", "TimeUS,Inst,Volt,VoltR,Curr,CurrTot,EnrgTot,Temp,Res,RemPct,H,SH")
    w.define("RCOU", "QHHHHHHHHHHHHHH", "TimeUS,C1,C2,C3,C4,C5,C6,C7,C8,C9,C10,C11,C12,C13,C14")
    w.define("ATT", "QccccCCffB", "TimeUS,DesRoll,Roll,DesPitch,Pitch,DesYaw,Yaw,ErrRP,ErrYaw,AEKF")
    w.define("CTUN", "Qffffffffffhh", "TimeUS,ThI,ABst,ThO,ThH,DAlt,Alt,BAlt,DSAlt,SAlt,TAlt,DCRt,CRt")
    w.define("IMU", "QBffffffIIfBBH", "TimeUS,I,GyrX,GyrY,GyrZ,AccX,AccY,AccZ,EG,EA,T,GH,AH,GHz")


def make_flight(path, faults: set[str] | None = None, *, duration: float = 300.0, rate: float = 10.0,
                seed: int = 0, filler_hz: float = 0.0, firmware: str = "4.5.7") -> None:
    faults = set(faults or ())
    unknown = faults - FAULTS
    assert not unknown, unknown
    rng = np.random.default_rng(seed)
    w = DataFlashWriter()
    _define(w)
    us = lambda t: int(t * 1e6) + 1_000_000  # noqa: E731 - log clock starts 1 s after boot

    t_arm, t_disarm = 5.0, duration - 8.0
    t_up, t_top, t_down, t_land = 8.0, 15.0, duration - 25.0, duration - 12.0
    end = duration
    if "brownout" in faults:
        end = 200.0  # log stops mid-air, no disarm
    if "motor_failure" in faults:
        t_fail = 180.0
        end = min(end, t_fail + 10)

    w.write("MSG", us(0.01), f"ArduCopter V{firmware} (2a1b3c4d)")
    w.write("MSG", us(0.02), "Frame: QUAD/X")
    params = {"FS_EKF_THRESH": 0.8, "BATT_LOW_VOLT": 14.0, "BATT_MONITOR": 4, "MOT_PWM_MIN": 1000,
              "MOT_PWM_MAX": 2000, "FRAME_CLASS": 1, "SERVO1_FUNCTION": 33, "SERVO2_FUNCTION": 34,
              "SERVO3_FUNCTION": 35, "SERVO4_FUNCTION": 36}
    for k, v in params.items():
        w.write("PARM", us(0.03), k, v, v)
    w.write("MODE", us(0.05), 0, 0, 1)

    def alt_at(t):
        if t < t_up or t > t_land:
            return 0.0
        if t < t_top:
            return 20.0 * (t - t_up) / (t_top - t_up)
        if t < t_down:
            return 20.0
        return 20.0 * (1 - (t - t_down) / (t_land - t_down))

    armed = False
    crashed = False
    curr_tot = 0.0
    lat0, lng0 = 19.0760, 72.8777
    steps = int(end * rate)
    filler_every = int(filler_hz / rate) if filler_hz else 0
    for i in range(steps):
        t = i / rate
        if not armed and not crashed and t >= t_arm and t < t_disarm:
            armed = True
            w.write("ARM", us(t), 1, 0, 0, 0)
            w.write("EV", us(t), 10)
            w.write("MODE", us(t), 5, 5, 1)
        if armed and t >= t_disarm and "brownout" not in faults:
            armed = False
            w.write("EV", us(t), 18)
            w.write("ARM", us(t), 0, 0, 0, 0)
            w.write("EV", us(t), 11)
        alt = alt_at(t)
        flying = alt > 0.5
        # ---- attitude and motors
        des_r = 3.0 * math.sin(0.2 * t) if flying else 0.0
        des_p = 2.0 * math.cos(0.15 * t) if flying else 0.0
        roll = des_r + rng.normal(0, 0.4)
        pitch = des_p + rng.normal(0, 0.4)
        thr = 0.5 if flying else (0.05 if armed else 0.0)
        motors = np.full(4, 1000 + 1000 * thr) + rng.normal(0, 8, 4)
        if "motor_imbalance" in faults and flying:
            motors[2] = 1000 + 1000 * thr * 1.18
        if "motor_failure" in faults and t >= t_fail:
            motors[2] = 2000.0
            roll = des_r + min(70.0, (t - t_fail) * 25)
        if not armed:
            motors[:] = 1000
        rcou = [int(m) for m in motors] + [1500] * 10
        w.write("RCOU", us(t), *rcou)
        w.write("ATT", us(t), des_r, roll, des_p, pitch, 90.0, 90.0 + rng.normal(0, 0.5), 0.1, 0.1, 0)
        w.write("CTUN", us(t), thr, 0, thr, 0.5, alt, alt + rng.normal(0, 0.1), alt, 0, 0, 0, 0, 0)
        # ---- vibration
        if flying:
            vx, vy, vz = rng.normal(8, 1.0), rng.normal(8, 1.0), rng.normal(12, 1.5)
        else:
            vx, vy, vz = abs(rng.normal(1, 0.2)), abs(rng.normal(1, 0.2)), abs(rng.normal(1.5, 0.2))
        clip = 0
        if "vibration" in faults and 120 <= t < 150:
            vz = rng.normal(45, 3)
        if "vibration_severe" in faults and 120 <= t < 140:
            vz = rng.normal(72, 4)
        if "vibration_severe" in faults and t >= 100:
            clip = int((t - 100) * 3)
        for imu in (0, 1):
            w.write("VIBE", us(t), imu, vx, vy, vz, clip)
        # ---- GPS
        sats, hdop = 18, 0.7
        if "gps_glitch" in faults and 100 <= t < 130:
            sats, hdop = 7, 3.2
        lat = lat0 + 0.00005 * math.sin(0.01 * t)
        lng = lng0 + 0.00005 * math.cos(0.01 * t)
        if i % 2 == 0:  # GPS at 5 Hz
            w.write("GPS", us(t), 0, 3, int(t * 1000) % 604800000, 2400, sats, hdop, lat, lng, 12 + alt,
                    1.2 if flying else 0.0, 0, 0, 0, 0)
        # ---- EKF
        sv, sp, sm = (abs(rng.normal(0.1, 0.03)) for _ in range(3))
        if "ekf" in faults and 140 <= t < 145:
            sv, sp = 1.3, 1.2
        w.write("XKF4", us(t), 0, sv, sp, 0.05, sm, 0.1, 0.0, 0, 0, 0, 0, 0, 0, 0)
        w.write("XKF1", us(t), 0, roll + rng.normal(0, 0.2), pitch, 90.0, 0, 0, 0, 0, 0, 0, -alt, 0, 0, 0, 0)
        w.write("AHR2", us(t), roll, pitch, 90.0, alt, lat, lng, 1, 0, 0, 0)
        # ---- power and battery
        vcc = 5.12 + rng.normal(0, 0.01)
        if "vcc_ripple" in faults and 150 <= t < 151:
            vcc = 4.78
        w.write("POWR", us(t), vcc, 0.0, 0, 0, 0)
        curr = 18.0 + rng.normal(0, 1) if flying else (1.0 if armed else 0.4)
        curr_tot += curr / rate / 3.6
        volt = 16.6 - 1.4 * (t / duration) - (0.4 if flying else 0.0)
        if "battery_low" in faults and t >= 220:
            volt = 13.6 - 0.002 * (t - 220)
        w.write("BAT", us(t), 0, volt, volt + 0.2, curr, curr_tot, 0, 25.0, 0.02, 80, 1, 0)
        for _ in range(filler_every):
            w.write("IMU", us(t), 0, *rng.normal(0, 0.01, 3), 0, 0, -9.8, 0, 0, 35.0, 1, 1, 400)

        # ---- events
        if "gps_glitch" in faults:
            if abs(t - 110) < 1e-9:
                w.write("ERR", us(t), 11, 2)
            if abs(t - 130) < 1e-9:
                w.write("ERR", us(t), 11, 0)
        if "ekf" in faults:
            if abs(t - 141) < 1e-9:
                w.write("ERR", us(t), 16, 2)
            if abs(t - 146) < 1e-9:
                w.write("ERR", us(t), 16, 0)
        if "battery_low" in faults and abs(t - 230) < 1e-9:
            w.write("ERR", us(t), 6, 1)
            w.write("MODE", us(t), 6, 6, 4)
        if "radio_failsafe" in faults:
            if abs(t - 160) < 1e-9:
                w.write("ERR", us(t), 5, 1)
                w.write("MODE", us(t), 6, 6, 3)
            if abs(t - 175) < 1e-9:
                w.write("ERR", us(t), 5, 0)
        if "motor_failure" in faults and abs(t - (t_fail + 4)) < 1e-9:
            w.write("ERR", us(t), 12, 1)  # crash check disarms the motors
            w.write("ARM", us(t), 0, 0, 0, 0)
            w.write("EV", us(t), 11)
            armed, crashed = False, True
    w.save(path)
