"""Flight summary numbers for the report header. Missing data gives None, never 0."""
from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.models import FlightContext, FlightSummary


def _haversine_m(lat, lng) -> float:
    lat, lng = np.radians(np.asarray(lat, float)), np.radians(np.asarray(lng, float))
    if lat.size < 2:
        return 0.0
    dlat, dlng = np.diff(lat), np.diff(lng)
    a = np.sin(dlat / 2) ** 2 + np.cos(lat[:-1]) * np.cos(lat[1:]) * np.sin(dlng / 2) ** 2
    return float(np.sum(2 * 6_371_000 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))))


MIN_CURRENT_A = 0.5  # below this while armed, the current sensor isn't really reporting


def took_off(ctx: FlightContext) -> bool | None:
    """Did it leave the ground while armed? None if the log has neither a land detector nor altitude."""
    land = ctx.table("LAND")
    if land is not None and "Landed" in land.columns:
        return bool(((land["Landed"] < 0.5) & W.mask(land["t"], ctx.armed)).any())
    ctun = ctx.table("CTUN")
    if ctun is not None and "Alt" in ctun.columns and ctun["Alt"].notna().any():
        lim = ctx.cfg.value("context.flying_alt_m")
        return bool(((ctun["Alt"] > lim) & W.mask(ctun["t"], ctx.armed)).any())
    return None


def primary(df, col: str):
    """Rows of instance 0 when the message has an instance column."""
    if df is not None and col in df.columns:
        return df[df[col] == df[col].min()]
    return df


def flight_summary(ctx: FlightContext) -> FlightSummary:
    log = ctx.log
    max_alt = distance = max_speed = used = None

    ctun = ctx.table("CTUN")
    if ctun is not None and "Alt" in ctun.columns:
        m = W.mask(ctun["t"], ctx.armed)
        if m.any():
            max_alt = round(float(ctun["Alt"][m].max()), 1)

    gps = primary(ctx.table("GPS"), "I")
    if gps is not None and {"Lat", "Lng", "Status"} <= set(gps.columns):
        g = gps[W.mask(gps["t"], ctx.armed) & (gps["Status"] >= 3)]
        if len(g) >= 2:
            distance = round(_haversine_m(g["Lat"], g["Lng"]), 0)
        if len(g) and "Spd" in g.columns:
            max_speed = round(float(g["Spd"].max()), 1)

    bat = primary(ctx.table("BAT"), "Inst")
    if bat is not None and "CurrTot" in bat.columns and len(bat) >= 2:
        armed = W.mask(bat["t"], ctx.armed)
        cur = bat["Curr"][armed] if "Curr" in bat.columns and armed.any() else None
        # No current sensor (or nothing drew current): the total is not a measurement, so leave it blank.
        measured = (cur is None or float(cur.abs().max()) >= MIN_CURRENT_A) and float(bat["CurrTot"].abs().max()) > 0
        if measured:
            used = round(float(bat["CurrTot"].iloc[-1] - bat["CurrTot"].iloc[0]), 0)

    return FlightSummary(
        vehicle=log.meta.vehicle,
        autopilot=log.meta.autopilot,
        firmware=log.meta.firmware,
        firmware_ok=log.meta.firmware_ok,
        start_utc=log.meta.start_utc,
        duration_s=round(log.meta.duration_s, 1),
        armed_s=round(W.total(ctx.armed), 1),
        max_alt_m=max_alt,
        distance_m=distance,
        max_speed_ms=max_speed,
        battery_used_mah=used,
        took_off=took_off(ctx),
    )
