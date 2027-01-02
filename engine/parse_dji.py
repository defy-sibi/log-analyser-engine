"""DJI flight record (.txt, written by DJI's app) -> LogData.

pydjirecord decodes the file. Records from version 13 on are encrypted: the file carries locked keys, which DJI
unlocks for holders of an App Key. Only those locked keys are sent to DJI, never the flight itself.

The app records far less than the drone does, so five of the eight checks have nothing to work on. They are listed
in UNAVAILABLE with the reason the report shows.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd

from engine.clean import believable_date, believable_start
from engine.models import LogData, LogMeta
from engine.parse import ParseError

log = logging.getLogger("defy.engine")

NEWEST_VERSION = 14
RECORD_HZ = 10.0  # the app writes one flight-status record every 0.1 s
MIN_FLAG_S = 0.3  # a warning flag shorter than this is noise
GPS_LEVEL_OK = 3  # DJI's 0-5 signal scale: from 3 DJI's own reader treats the position as valid

UNAVAILABLE = {
    "vibration": "DJI's app log has no vibration readings.",
    "ekf": "DJI's app log doesn't include the errors in the drone's own position and tilt estimates.",
    "power": "DJI's app log has no supply voltage for the flight controller.",
    "attitude": "DJI's app log has the drone's actual tilt but not the tilt it was aiming for, so the two can't be compared.",
    "motors": "DJI's app log has no output for each motor.",
}

LABELS = {
    "GPS.NSats": "Satellites", "GPS.Level": "GPS signal level (0-5)",
    "BAT.Volt": "Battery voltage (V)", "BAT.Curr": "Battery current (A)",
    "BAT.CellMin": "Lowest cell (V)", "BAT.CellMax": "Highest cell (V)", "BAT": "battery data", "GPS": "GPS data",
}

# ERR subsystems for DJI (texts in errcodes.py): the reason for an automatic action, and warning flags.
SUBSYS_ACTION, SUBSYS_FLAG = 110, 111
FLAGS = {1: "is_motor_blocked", 2: "is_compass_error", 3: "is_barometer_dead_in_air", 4: "is_not_enough_force",
         5: "is_vibrating"}


def is_dji(head: bytes) -> bool:
    """These files have no signature: check that the first header fields make sense together."""
    if len(head) < 12:
        return False
    offset, length, version = int.from_bytes(head[:8], "little"), int.from_bytes(head[8:10], "little"), head[10]
    return offset < 2**31 and 0 < length <= 4096 and 1 <= version <= 40


def _keychains(dji, api_key: str | None):
    """(keys for records(), feature points every group has a key for). Both None for unencrypted versions."""
    if dji.version < 13:
        return None, None
    from pydjirecord.error import ApiError, ApiKeyError
    from pydjirecord.keychain.feature_point import FeaturePoint

    if not api_key:
        raise ParseError("DJI_UNAVAILABLE", "no App Key")
    try:
        chains = dji.fetch_keychains(api_key, cache=False)  # never write a pilot's keys to disk
    except (ApiKeyError, ApiError, ValueError) as e:
        # Ours or DJI's to fix, not the pilot's: an error, so it reaches the incident log.
        log.error("DJI didn't unlock a log", extra={"reason": str(e)[:200]})
        raise ParseError("DJI_UNAVAILABLE", type(e).__name__) from e
    have = [{k.feature_point for k in group if k.aes_key and k.aes_iv} for group in chains]
    common = set.intersection(*have) if have else set()
    if int(FeaturePoint.BASE) not in common:
        log.error("DJI's reply had no key for the flight data")
        raise ParseError("DJI_UNAVAILABLE", "no key for the flight data")
    return chains, common


def _times(n: int, stamps: list[tuple[int, float]]) -> np.ndarray:
    """Seconds from the start for each flight-status record: from the app's clock when it is usable."""
    steady = np.arange(n) / RECORD_HZ
    if len(stamps) >= 2:
        i, s = np.array([x[0] for x in stamps], float), np.array([x[1] for x in stamps], float)
        covered = (i[-1] - i[0]) / RECORD_HZ
        if covered > 0 and (np.diff(s) >= -1.0).all() and 0.5 <= (s[-1] - s[0]) / covered <= 3:
            i, first = np.unique(i, return_index=True)
            s = np.maximum.accumulate(s[first])
            t = np.interp(np.arange(n), i, s)
            before, after = np.arange(n) < i[0], np.arange(n) > i[-1]
            t[before] = s[0] - (i[0] - np.arange(n)[before]) / RECORD_HZ
            t[after] = s[-1] + (np.arange(n)[after] - i[-1]) / RECORD_HZ
            return t - t[0]
    return steady


def _changes(values) -> list[int]:
    """Indexes where the value differs from the one before, including the first."""
    v = np.asarray(values)
    return [0, *(np.flatnonzero(v[1:] != v[:-1]) + 1).tolist()] if len(v) else []


def _vehicle(product) -> str:
    name = product.name
    if name == "NONE" or name.startswith("UNKNOWN"):
        return "DJI drone"
    words = [w if w in ("FPV", "RTK", "SE", "V2") else w.capitalize() for w in name.split("_")]
    text = " ".join(words)
    for a, b in (("Phantom", "Phantom "), ("Matrice", "Matrice "), ("Inspire", "Inspire "), ("Mini", "Mini "),
                 ("Mavic2", "Mavic 2"), ("Mavic3", "Mavic 3"), ("Air2s", "Air 2S"), ("Air2", "Air 2"), ("Avata2", "Avata 2")):
        text = text.replace(a, b)
    return "DJI " + " ".join(text.split())


def _battery(rows: dict[int, list[dict]], info: dict[int, dict]) -> pd.DataFrame | None:
    """One table for the whole drone. Packs in a multi-battery drone are in parallel: the weakest sets the
    voltage, currents add up."""
    packs = []
    for idx, recs in sorted(rows.items()):
        df = pd.DataFrame(recs).groupby("t", as_index=False).last().sort_values("t")
        df = df.set_index("t").ffill()
        if "Volt" not in df.columns or not (df["Volt"] > 0).any():
            continue
        df = df[df["Volt"] > 0]
        if "Remain" in df.columns and (df["Remain"] > 0).any():
            remain = df["Remain"].where(df["Remain"] > 0).ffill().bfill()
            df["CurrTot"] = (remain.iloc[0] - remain).clip(lower=0).cummax()
        for k, v in info.get(idx, {}).items():
            df[k] = v
        packs.append(df.drop(columns=["Remain"], errors="ignore"))
    if not packs:
        return None
    grid = packs[0].index
    for p in packs[1:]:
        grid = grid.union(p.index)
    packs = [p.reindex(grid).ffill().bfill() for p in packs]
    how = {"Volt": "min", "Cells": "max", "CellMin": "min", "CellMax": "max", "CellDev": "max", "Temp": "max",
           "Curr": "sum", "CurrTot": "sum", "Cycles": "max", "Health": "min"}
    out = {}
    for col, fn in how.items():
        cols = [p[col] for p in packs if col in p.columns]
        if cols:
            out[col] = getattr(pd.concat(cols, axis=1), fn)(axis=1).astype(float)
    df = pd.DataFrame(out)
    df["Packs"] = float(len(packs))
    return df.rename_axis("t").reset_index()


def parse_dji(path: Path, on_progress: Callable[[int], None] | None = None, api_key: str | None = None) -> LogData:
    from pydjirecord import DJILog
    from pydjirecord.keychain.feature_point import FeaturePoint, feature_point_for_record
    from pydjirecord.layout.details import _BATTERY_CELL_NUM
    from pydjirecord.record.app_serious_warn import AppSeriousWarn
    from pydjirecord.record.app_tip import AppTip
    from pydjirecord.record.app_warn import AppWarn
    from pydjirecord.record.center_battery import CenterBattery
    from pydjirecord.record.custom import Custom
    from pydjirecord.record.osd import OSD
    from pydjirecord.record.smart_battery import SmartBattery
    from pydjirecord.record.smart_battery_group import (
        SmartBatteryDynamic,
        SmartBatterySingleVoltage,
        SmartBatteryStatic,
    )

    raw = Path(path).read_bytes()
    if len(raw) > 10 and raw[10] > NEWEST_VERSION:
        raise ParseError("DJI_TOO_NEW", f"version {raw[10]}")
    try:
        dji = DJILog.from_bytes(raw)
    except Exception as e:  # noqa: BLE001 - any reader failure means the log is unreadable
        raise ParseError("PARSE_FAILED", str(e)) from e
    if on_progress:
        on_progress(5)
    chains, usable = _keychains(dji, api_key)
    if on_progress:
        on_progress(15)
    try:
        records = dji.records(chains)
    except Exception as e:  # noqa: BLE001
        raise ParseError("PARSE_FAILED", str(e)) from e
    if on_progress:
        on_progress(80)

    osd: list[OSD] = []
    stamps: list[tuple[int, float]] = []
    texts: list[tuple[int, str]] = []
    # Battery readings by where they came from: the newest drones' own record first, the app's summary last.
    group: dict[int, list[dict]] = {}
    center: dict[int, list[dict]] = {}
    basic: dict[int, list[dict]] = {}
    info: dict[int, dict] = {}
    for r in records:
        if usable is not None:
            fp = feature_point_for_record(r.record_type, dji.version)
            if fp != FeaturePoint.PLAINTEXT and int(fp) not in usable:
                continue  # still encrypted: reading it would give nonsense
        d = r.data
        if isinstance(d, OSD):
            osd.append(d)
            continue
        if not osd:
            i = 0
        else:
            i = len(osd) - 1
        if isinstance(d, Custom):
            if d.update_timestamp.year >= 2010:
                stamps.append((i, d.update_timestamp.timestamp()))
        elif isinstance(d, SmartBatteryDynamic):
            group.setdefault(d.index, []).append({"i": i, "Volt": d.current_voltage, "Curr": d.current_current,
                                                  "Remain": d.remained_capacity, "Temp": d.temperature,
                                                  "Cells": d.cell_count})
        elif isinstance(d, SmartBatterySingleVoltage):
            cells = [v for v in d.cell_voltages if 2.0 < v < 4.6]
            if cells and len(cells) == d.cell_count:
                group.setdefault(d.index, []).append({"i": i, "CellMin": min(cells), "CellMax": max(cells),
                                                      "CellDev": max(cells) - min(cells), "Cells": len(cells)})
        elif isinstance(d, SmartBatteryStatic) and d.designed_capacity:
            info[d.index] = {"Cycles": d.loop_times, **({"Health": d.battery_life} if 0 < d.battery_life <= 100 else {})}
        elif isinstance(d, CenterBattery):
            row = {"i": i, "Volt": d.voltage, "Curr": abs(d.current), "Remain": d.current_capacity,
                   "Cycles": d.number_of_discharges}
            if dji.version >= 8:
                row["Temp"] = d.temperature
            cells = [v for v in (d.voltage_cell1, d.voltage_cell2, d.voltage_cell3, d.voltage_cell4, d.voltage_cell5,
                                 d.voltage_cell6) if 2.0 < v < 4.6]
            if len(cells) >= 2 and abs(sum(cells) - d.voltage) < 0.5 * len(cells):
                row |= {"CellMin": min(cells), "CellMax": max(cells), "CellDev": max(cells) - min(cells),
                        "Cells": len(cells)}
            center.setdefault(1, []).append(row)
        elif isinstance(d, SmartBattery):
            basic.setdefault(1, []).append({"i": i, "Volt": d.voltage})
        elif isinstance(d, AppSeriousWarn | AppWarn | AppTip) and d.message:
            level = "Critical: " if isinstance(d, AppSeriousWarn) else "Alert: " if isinstance(d, AppWarn) else ""
            texts.append((i, level + d.message))
    del records

    if not osd:
        raise ParseError("PARSE_FAILED", "no flight data")
    lat, lon = np.array([o.latitude for o in osd]), np.array([o.longitude for o in osd])
    height = np.array([o.altitude for o in osd])
    # DJI writes an out-of-range position until it has a fix, so judge only the fields that are always filled in.
    sane = np.array([o.gps_level <= 5 and o.gps_num <= 60 and abs(o.pitch) <= 180 and abs(o.roll) <= 180 for o in osd])
    if sane.mean() < 0.9:
        raise ParseError("PARSE_FAILED", "flight data doesn't make sense")

    t = _times(len(osd), stamps)
    level, sats = np.array([o.gps_level for o in osd], float), np.array([o.gps_num for o in osd], float)
    located = (np.abs(lat) <= 90) & (np.abs(lon) <= 180) & ~((np.abs(lat) < 1e-6) & (np.abs(lon) < 1e-6))
    motors = np.array([o.is_motor_up for o in osd])
    ground = np.array([int(o.ground_or_sky) == 0 for o in osd])
    in_use = np.array([o.is_gps_valid for o in osd])
    tables: dict[str, pd.DataFrame] = {
        "GPS": pd.DataFrame({"t": t, "Lat": np.where(located, lat, np.nan), "Lng": np.where(located, lon, np.nan),
                             "NSats": sats, "Level": level,
                             "Spd": np.hypot([o.speed_x for o in osd], [o.speed_y for o in osd]),
                             "Status": np.where(located & in_use & (level >= GPS_LEVEL_OK), 3.0, 1.0)}),
        "CTUN": pd.DataFrame({"t": t, "Alt": height}),
        "LAND": pd.DataFrame({"t": t, "Landed": ground.astype(float)}),
    }
    arm = _changes(motors)
    tables["ARM"] = pd.DataFrame({"t": t[arm], "ArmState": motors[arm].astype(float)})
    events = [(t[i], 110 if motors[i] else 111) for i in arm[1:]]
    events += [(t[i], 18 if ground[i] else 28) for i in _changes(ground)[1:] if motors[i] or motors[i - 1]]
    if events:
        tables["EV"] = pd.DataFrame(sorted(events), columns=["t", "Id"])
    modes = np.array([int(o.flight_mode) for o in osd])
    ch = _changes(modes)
    tables["MODE"] = pd.DataFrame({"t": t[ch], "ModeNum": modes[ch].astype(float)})

    errors: list[tuple[float, int, int]] = []
    actions = np.where(motors, [int(o.flight_action) for o in osd], 0)
    errors += [(t[i], SUBSYS_ACTION, int(actions[i])) for i in _changes(actions) if actions[i] in ACTIONS]
    for code, name in FLAGS.items():
        on = np.array([bool(getattr(o, name)) for o in osd]) & motors & ~ground
        edges = _changes(on)
        for a, b in zip(edges, [*edges[1:], len(on)]):
            if on[a] and t[min(b, len(t) - 1)] - t[a] >= MIN_FLAG_S:
                errors.append((t[a], SUBSYS_FLAG, code))
    if errors:
        tables["ERR"] = pd.DataFrame(sorted(errors), columns=["t", "Subsys", "ECode"])

    rows = next((x for x in (group, center, basic) if any("Volt" in y for z in x.values() for y in z)), {})
    for recs in rows.values():
        for rec in recs:
            rec["t"] = float(t[rec.pop("i")])
    bat = _battery(rows, info if rows is group else {})
    if bat is not None:
        if "Cells" not in bat.columns and int(dji.details.product_type) in _BATTERY_CELL_NUM:
            bat["Cells"] = float(dji.details.product_type.battery_cell_num)
        tables["BAT"] = bat

    started = believable_start((s for _, s in stamps), lambda s: pd.Timestamp(s, unit="s", tz="UTC").floor("us").to_pydatetime())
    if started is None and believable_date(dji.details.start_time):
        started = dji.details.start_time.replace(microsecond=0)
    meta = LogMeta(vehicle=_vehicle(dji.details.product_type), firmware="", firmware_ok=True, board=None, ekf_msg=None,
                   start_utc=started,
                   duration_s=float(t[-1]), autopilot="DJI")
    if on_progress:
        on_progress(100)
    return LogData(meta=meta, tables=tables, params={}, texts=[(float(t[i]), m) for i, m in texts], labels=LABELS,
                   motor_map={}, unavailable=UNAVAILABLE)


# FlightAction values worth reporting: the drone took over from the pilot because something was wrong.
ACTIONS = {1, 2, 3, 4, 5, 6, 7, 15, 19, 20, 21, 22, 28, 29, 30, 31, 32, 33, 34}
