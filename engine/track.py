"""The flight path for the report map: where the drone was while armed, thinned to a few hundred points.

Stored with the report's plot series under the id "map" and deleted with the report after 7 days.
Events and flagged windows are placed on the path in the browser by time, so only t/lat/lon are kept.
"""
from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.models import FlightContext

MAX_POINTS = 1000
MAX_JUMP_M = 2000.0  # a fix farther than this from the previous one is a glitch, not flight


def _primary(df, col: str):
    if df is None or col not in df.columns:
        return df
    return df[df[col] == df[col].min()]


def _step_m(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    la, lo = np.radians(lat), np.radians(lon)
    a = np.sin(np.diff(la) / 2) ** 2 + np.cos(la[:-1]) * np.cos(la[1:]) * np.sin(np.diff(lo) / 2) ** 2
    return 2 * 6371000.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def flight_track(ctx: FlightContext, max_points: int = MAX_POINTS) -> dict | None:
    """{"t": [...], "lat": [...], "lon": [...]} or None when the log has no usable GPS fix while armed."""
    gps = _primary(ctx.table("GPS"), "I")
    if gps is None or not {"Lat", "Lng"} <= set(gps.columns) or gps.empty:
        return None
    keep = np.ones(len(gps), bool)
    if ctx.armed:
        keep &= W.mask(gps["t"], ctx.armed)
    if "Status" in gps.columns:
        keep &= gps["Status"].to_numpy() >= 3  # 3D fix or better
    t = gps["t"].to_numpy(float)[keep]
    lat = gps["Lat"].to_numpy(float)[keep]
    lon = gps["Lng"].to_numpy(float)[keep]
    ok = np.isfinite(lat) & np.isfinite(lon) & (np.abs(lat) <= 90) & (np.abs(lon) <= 180) \
        & ~((lat == 0) & (lon == 0))
    t, lat, lon = t[ok], lat[ok], lon[ok]
    if t.size < 2:
        return None
    # Drop isolated glitches: points that jump far from the previous kept point.
    sel = [0]
    for i in range(1, t.size):
        j = sel[-1]
        if _step_m(lat[[j, i]], lon[[j, i]])[0] <= MAX_JUMP_M:
            sel.append(i)
    t, lat, lon = t[sel], lat[sel], lon[sel]
    if t.size < 2:
        return None
    if t.size > max_points:
        idx = np.unique(np.linspace(0, t.size - 1, max_points).round().astype(int))
        t, lat, lon = t[idx], lat[idx], lon[idx]
    return {"t": [round(float(v), 1) for v in t],
            "lat": [round(float(v), 6) for v in lat],  # ~0.1 m
            "lon": [round(float(v), 6) for v in lon]}
