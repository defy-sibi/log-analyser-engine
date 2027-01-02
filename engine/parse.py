"""Flight log -> LogData. ArduPilot DataFlash (.bin) is parsed here; PX4 ULog (.ulg) in parse_ulog, DJI (.txt) in
parse_dji.

pymavlink's DFReader indexes the file (its C fast indexer when available) and gives every
message type's byte offsets. Instead of unpacking messages one at a time in Python, we gather the
needed types' bytes with numpy and view them as structured arrays, which keeps a 100 MB log well
inside the time budget.
"""
from __future__ import annotations

import contextlib
import io
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from pymavlink import DFReader

from engine.clean import (
    believable_start,
    believable_times,
    damage_note,
    readable_settings,
    sections_note,
    settings_note,
)
from engine.models import LogData, LogMeta

NEEDED_TYPES = [
    "VIBE", "GPS", "XKF1", "XKF4", "NKF1", "NKF4", "AHR2", "POWR", "BAT", "RCOU",
    "ATT", "CTUN", "ERR", "EV", "MODE", "MSG", "ARM", "PARM",
    "CURR", "EKF1", "EKF4",  # older firmware: battery in CURR, EKF1 logged as EKF1..EKF4
]
HEADER = b"\xa3\x95"
SNIFF_BYTES = 16

_STRUCT_TO_NP = {
    "b": "i1", "B": "u1", "h": "<i2", "H": "<u2", "i": "<i4", "I": "<u4",
    "q": "<i8", "Q": "<u8", "f": "<f4", "d": "<f8", "c": "S1", "?": "u1",
}
_VERSION_RE = re.compile(
    r"^(ArduCopter|ArduPlane|ArduRover|ArduSub|AntennaTracker|Blimp|APM:Copter|APM:Plane|APM:Rover)"
    r"\s+V?(\d+\.\d+(?:\.\d+)?)"
)
_GPS_EPOCH = datetime(1980, 1, 6, tzinfo=UTC)
_LEAP_SECONDS = 18


class ParseError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def is_dataflash(head: bytes) -> bool:
    return head[:2] == HEADER


def log_format(head: bytes) -> str | None:
    """'dataflash', 'ulog', 'dji' or None, from the first SNIFF_BYTES of a file."""
    from engine.parse_dji import is_dji
    from engine.parse_ulog import is_ulog

    if is_dataflash(head):
        return "dataflash"
    if is_ulog(head):
        return "ulog"
    if is_dji(head):
        return "dji"
    return None


def _dtype_for(msg_struct: str, columns: list[str]) -> np.dtype | None:
    """numpy dtype equivalent to a pymavlink struct string such as '<QBfffI'."""
    tokens = re.findall(r"(\d*)([a-zA-Z?])", msg_struct.lstrip("<>=!@"))
    if len(tokens) != len(columns):
        return None
    fields = []
    for (count, code), name in zip(tokens, columns):
        n = int(count) if count else 1
        if code == "s":
            fields.append((name, f"S{n}"))
        elif code in _STRUCT_TO_NP:
            base = _STRUCT_TO_NP[code]
            fields.append((name, base) if n == 1 else (name, base, (n,)))
        else:
            return None
    return np.dtype(fields)


def _decode(b) -> str:
    if isinstance(b, bytes):
        return b.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    return str(b)


def _table(reader, data: np.ndarray, type_id: int) -> pd.DataFrame | None:
    fmt = reader.formats.get(type_id)
    offsets = reader.offsets[type_id]
    if fmt is None or not offsets:
        return None
    dtype = _dtype_for(fmt.msg_struct, fmt.columns)
    if dtype is None:
        return None
    body = fmt.len - 3
    offs = np.asarray(offsets, dtype=np.int64)
    offs = offs[offs + fmt.len <= data.size]  # a log cut by power loss can end mid-message
    if offs.size == 0:
        return pd.DataFrame()  # only one entry, and the log ends inside it: nothing is unreadable
    raw = data[(offs + 3)[:, None] + np.arange(body)]
    rec = np.ascontiguousarray(raw).view(dtype).reshape(-1)
    cols: dict[str, np.ndarray] = {}
    for i, name in enumerate(fmt.columns):
        col = rec[name]
        if col.ndim > 1:
            continue  # array fields are not used by any check
        if col.dtype.kind == "S":
            cols[name] = np.array([_decode(x) for x in col], dtype=object)
            continue
        mult = fmt.msg_mults[i] if i < len(fmt.msg_mults) else None
        cols[name] = col.astype(np.float64) * mult if mult else col.astype(np.float64)
    return pd.DataFrame(cols)


def _start_utc(gps: pd.DataFrame | None) -> datetime | None:
    if gps is None or not {"GWk", "GMS", "Status"} <= set(gps.columns):
        return None
    fix = gps[(gps["Status"] >= 3) & (gps["GWk"] > 0)]
    if fix.empty:
        return None
    return believable_start((r for _, r in fix.iterrows()), lambda r: _GPS_EPOCH + timedelta(
        weeks=float(r["GWk"]), milliseconds=float(r["GMS"]), seconds=-_LEAP_SECONDS - float(r["t"])))


def _detect_meta(texts: list[tuple[float, str]], tables: dict[str, pd.DataFrame], duration: float) -> LogMeta:
    vehicle, version = None, None
    for _, text in texts:
        m = _VERSION_RE.match(text.strip())
        if m:
            vehicle = {"APM:Copter": "ArduCopter", "APM:Plane": "ArduPlane", "APM:Rover": "ArduRover"}.get(
                m.group(1), m.group(1)
            )
            version = m.group(2)
            break
    if vehicle is None:
        ctun = tables.get("CTUN")
        if ctun is not None and {"ThO", "Alt"} <= set(ctun.columns):
            vehicle, version = "ArduCopter", "unknown"
        else:
            raise ParseError("UNSUPPORTED_VEHICLE", "no firmware banner and no Copter messages")
    if vehicle != "ArduCopter":
        raise ParseError("UNSUPPORTED_VEHICLE", vehicle)
    try:
        major = int(version.split(".")[0])
    except ValueError:
        major = 0
    ekf = next((p for p in ("XKF", "NKF", "EKF") if f"{p}4" in tables), None)
    return LogMeta(
        vehicle=vehicle,
        firmware=version,
        firmware_ok=major >= 4,
        board=None,
        ekf_msg=ekf,
        start_utc=_start_utc(tables.get("GPS")),
        duration_s=duration,
    )


def _legacy_battery(tables: dict[str, pd.DataFrame]) -> None:
    """Copter 3.x logged the battery in CURR, with volts and amps in hundredths."""
    curr = tables.get("CURR")
    if "BAT" in tables or curr is None or "Volt" not in curr.columns:
        return
    scale = 100.0 if float(curr["Volt"].median()) > 100 else 1.0
    bat = pd.DataFrame({"t": curr["t"], "Volt": curr["Volt"] / scale})
    if "Curr" in curr.columns:
        bat["Curr"] = curr["Curr"] / scale
    if "CurrTot" in curr.columns:
        bat["CurrTot"] = curr["CurrTot"]
    tables["BAT"] = bat


def parse_log(path: Path, on_progress: Callable[[int], None] | None = None,
              dji_api_key: str | None = None) -> LogData:
    path = Path(path)
    with open(path, "rb") as fh:
        fmt = log_format(fh.read(SNIFF_BYTES))
    if fmt == "ulog":
        from engine.parse_ulog import parse_ulog

        return parse_ulog(path, on_progress=on_progress)
    if fmt == "dji":
        from engine.parse_dji import parse_dji

        return parse_dji(path, on_progress=on_progress, api_key=dji_api_key)
    if fmt is None:
        raise ParseError("NOT_DATAFLASH")
    try:
        # pymavlink prints indexing warnings for damaged tails; keep them out of our logs
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            reader = DFReader.DFReader_binary(str(path), zero_time_base=False)
    except Exception as e:  # noqa: BLE001 - any reader failure means the log is unreadable
        raise ParseError("PARSE_FAILED", str(e)) from e

    data = np.frombuffer(reader.data_map, dtype=np.uint8)
    tables: dict[str, pd.DataFrame] = {}
    wanted, unreadable = [t for t in NEEDED_TYPES if t in reader.name_to_id], []
    for n, name in enumerate(wanted):
        try:
            df = _table(reader, data, reader.name_to_id[name])
            if df is None and reader.offsets[reader.name_to_id[name]]:
                unreadable.append(name)
        except Exception:  # noqa: BLE001 - one bad type must not sink the whole log
            df = None
            unreadable.append(name)
        if df is not None and not df.empty:
            tables[name] = df
        if on_progress:
            on_progress(int(100 * (n + 1) / max(1, len(wanted))))
    del data
    with contextlib.suppress(Exception):
        reader.close()

    if not tables:
        raise ParseError("PARSE_FAILED", "no readable messages")

    # A log that times its entries times all of them, so one without is a damaged description, not an old format.
    if any("TimeUS" in df.columns for df in tables.values()):
        for name in [n for n, df in tables.items() if not {"TimeUS", "TimeMS"} & set(df.columns)]:
            unreadable.append(name)
            del tables[name]

    # Rows with a garbled time go first: one would stretch the log by years.
    damaged = 0
    times = {n: df["TimeUS"].to_numpy() / 1e6 if "TimeUS" in df.columns else df["TimeMS"].to_numpy() / 1e3
             for n, df in tables.items() if "TimeUS" in df.columns or "TimeMS" in df.columns}
    for name, ok in believable_times(times).items():
        if ok.all():
            continue
        damaged += int((~ok).sum())
        if name in ("PARM", "MSG") and ok.any():  # the setting or text still counts, only its time is wrong
            col = "TimeUS" if "TimeUS" in tables[name].columns else "TimeMS"
            tables[name].loc[~ok, col] = tables[name].loc[ok, col].min()
        elif ok.any():
            tables[name] = tables[name][ok].reset_index(drop=True)
        elif name not in ("PARM", "MSG"):
            del tables[name]

    # Time base: seconds from the first timestamped message.
    t0 = None
    for df in tables.values():
        if "TimeUS" in df.columns and len(df):
            v = float(df["TimeUS"].min())
            t0 = v if t0 is None else min(t0, v)
    t0 = t0 or 0.0
    duration = 0.0
    for name, df in tables.items():
        if "TimeUS" in df.columns:
            df.insert(0, "t", (df["TimeUS"] - t0) / 1e6)
        elif "TimeMS" in df.columns:
            df.insert(0, "t", (df["TimeMS"] - t0 / 1e3) / 1e3)
        else:
            df.insert(0, "t", 0.0)
        df.sort_values("t", inplace=True, kind="stable")
        df.reset_index(drop=True, inplace=True)
        if name not in ("PARM", "MSG") and len(df):
            duration = max(duration, float(df["t"].iloc[-1]))

    _legacy_battery(tables)

    parm = tables.get("PARM")
    params, lost = readable_settings(zip(parm["Name"], parm["Value"]) if parm is not None else ())
    texts: list[tuple[float, str]] = []
    if "MSG" in tables:
        texts = [(float(t), str(m)) for t, m in zip(tables["MSG"]["t"], tables["MSG"]["Message"])]

    meta = _detect_meta(texts, tables, duration)
    return LogData(meta=meta, tables=tables, params=params, texts=texts, unreadable_settings=lost,
                   unreadable_tables=unreadable, damaged=damaged > 0 or bool(lost or unreadable),
                   notes=([sections_note(unreadable)] if unreadable else []) + ([damage_note(damaged)] if damaged else []) + ([settings_note(lost)] if lost else []))
