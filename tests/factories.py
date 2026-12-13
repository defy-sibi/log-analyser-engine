"""Synthetic LogData / FlightContext builders for fast unit tests.

    ctx = make_ctx(tables={"VIBE": series(t=range_s(0, 600, hz=10), VibeX=noise(8, 2), ...)},
                   armed=[(0, 600)], flying=[(5, 595)])
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from engine.models import FlightContext, LogData, LogMeta
from engine.thresholds import load_thresholds

_rng = np.random.default_rng(42)


class _Lazy:
    """A signal recipe evaluated against the time axis passed to `series`."""

    def __init__(self, fn):
        self.fn = fn


def range_s(start: float, end: float, hz: float = 10) -> np.ndarray:
    return np.arange(start, end, 1.0 / hz)


def const(v: float) -> _Lazy:
    return _Lazy(lambda t: np.full(t.size, float(v)))


def noise(mean: float, sd: float) -> _Lazy:
    return _Lazy(lambda t: _rng.normal(mean, sd, t.size))


def step(base: float, to: float, at: float, until: float | None = None) -> _Lazy:
    def f(t):
        y = np.full(t.size, float(base))
        m = (t >= at) & (t < (until if until is not None else np.inf))
        y[m] = to
        return y
    return _Lazy(f)


def ramp(start: float, end: float) -> _Lazy:
    return _Lazy(lambda t: np.linspace(start, end, t.size))


def spike(base: float, to: float, at: float, width: float = 0.1) -> _Lazy:
    return step(base, to, at, at + width)


def series(t, **cols) -> pd.DataFrame:
    t = np.asarray(t, float)
    data = {"t": t}
    for k, v in cols.items():
        data[k] = v.fn(t) if isinstance(v, _Lazy) else (np.full(t.size, v) if np.isscalar(v) else np.asarray(v))
    return pd.DataFrame(data)


def make_log(tables: dict[str, pd.DataFrame] | None = None, params: dict[str, float] | None = None,
             duration: float | None = None, firmware: str = "4.5.7", ekf_msg: str | None = None) -> LogData:
    tables = tables or {}
    if duration is None:
        duration = max((float(df["t"].max()) for df in tables.values() if len(df)), default=600.0)
    if ekf_msg is None:
        ekf_msg = next((p for p in ("XKF", "NKF", "EKF") if f"{p}4" in tables), None)
    meta = LogMeta(vehicle="ArduCopter", firmware=firmware, firmware_ok=True, board=None, ekf_msg=ekf_msg,
                   start_utc=None, duration_s=duration)
    return LogData(meta=meta, tables=tables, params=params or {}, texts=[])


def make_ctx(tables=None, params=None, armed=None, flying=None, steady=None, motor_channels=None,
             ended_armed: bool = False, duration: float | None = None) -> FlightContext:
    log = make_log(tables, params, duration)
    d = log.meta.duration_s
    armed = armed if armed is not None else [(0.0, d)]
    flying = flying if flying is not None else armed
    return FlightContext(log=log, cfg=load_thresholds(), armed=armed, flying=flying,
                         steady=steady if steady is not None else flying,
                         motor_channels=motor_channels if motor_channels is not None else {1: 1, 2: 2, 3: 3, 4: 4},
                         ended_armed=ended_armed)
