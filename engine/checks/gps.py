from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import Check, err_rows, event_windows, flag, fmt_t, primary
from engine.models import CheckResult, FlightContext


class GpsCheck(Check):
    id = "gps"
    title = "GPS"
    required = [("GPS",)]
    threshold_keys = ["gps.hdop_warn", "gps.sats_warn", "gps.level_warn", "gps.min_s"]
    signals = ["GPS.NSats", "GPS.HDop", "GPS.Level"]

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        g = primary(ctx.table("GPS"), "I")
        armed = W.mask(g["t"], ctx.flying or ctx.armed)  # in the air if it flew, else while armed
        sats_used = cfg.resolve("gps.sats_warn", ctx.log.params)
        hdop_lim, sats_lim, min_s = cfg.value("gps.hdop_warn"), sats_used.value, cfg.value("gps.min_s")
        if "Status" in g.columns and armed.any() and not (g["Status"][armed] >= 3).any():
            return self.not_logged("No GPS fix at any point in the flight (indoor, or GPS not used), so GPS "
                                   "quality wasn't judged")
        flagged, notes = [], []
        if "HDop" in g.columns:
            ws = W.where(g["t"], (g["HDop"] > hdop_lim) & armed, min_duration=min_s)
            flagged += flag(ws, "warn", f"HDop above {hdop_lim:g}")
            if ws:
                notes.append(f"HDop above {hdop_lim:g} for {W.total(ws):.0f} s")
        if "NSats" in g.columns:
            ws = W.where(g["t"], (g["NSats"] < sats_lim) & armed, min_duration=min_s)
            flagged += flag(ws, "warn", f"fewer than {sats_lim:g} satellites")
            if ws:
                low = int(g["NSats"][W.mask(g["t"], ws)].min())
                notes.append(f"satellites dropped to {low} for {W.total(ws):.0f} s at {fmt_t(ws[0][0])}")
        if "Level" in g.columns:  # DJI gives its own 0-5 signal level instead of HDop and a fix type
            lim = cfg.value("gps.level_warn")
            ws = W.where(g["t"], (g["Level"] < lim) & armed, min_duration=min_s)
            flagged += flag(ws, "warn", f"GPS signal level below {lim:g} of 5")
            if ws:
                notes.append(f"weak GPS signal (level below {lim:g} of 5) for {W.total(ws):.0f} s at {fmt_t(ws[0][0])}")
        elif "Status" in g.columns:
            ws = W.where(g["t"], (g["Status"] < 3) & armed, min_duration=min_s)
            flagged += flag(ws, "warn", "no 3D fix")
            if ws:
                notes.append(f"no 3D fix for {W.total(ws):.0f} s")
        glitches = err_rows(ctx, 11, {2})
        if len(glitches):
            flagged += flag(event_windows(glitches["t"]), "fail", "GPS glitch")
            notes.insert(0, f"GPS glitch at {fmt_t(float(glitches['t'].iloc[0]))}")

        metrics = {}
        if armed.any():
            if "NSats" in g.columns:
                metrics["min_sats"] = (int(g["NSats"][armed].min()), "count")
            if "HDop" in g.columns:
                metrics["max_hdop"] = (round(float(g["HDop"][armed].max()), 2), "hdop")
                metrics["median_hdop"] = (round(float(np.median(g["HDop"][armed])), 2), "hdop")
            if "Level" in g.columns:
                metrics["min_signal_level"] = (int(g["Level"][armed].min()), "of 5")
        if notes:
            finding = notes[0][0].upper() + notes[0][1:]
            if len(notes) > 1:
                finding += f"; {notes[1]}"
        elif metrics:
            parts = []
            if "min_sats" in metrics:
                parts.append(f"at least {metrics['min_sats'][0]} satellites")
            if "max_hdop" in metrics:
                parts.append(f"HDop at most {metrics['max_hdop'][0]:.1f}")
            if "min_signal_level" in metrics:
                level = metrics["min_signal_level"][0]
                parts.append(f"signal level {'' if level == 5 else 'at least '}{level} of 5")
            finding = ("Healthy: " + " and ".join(parts)) if parts else "GPS healthy"
        else:
            finding = "No GPS data while armed"
        used = {"sats_warn": sats_used}
        if "Level" in g.columns:
            used["level_warn"] = cfg.get("gps.level_warn")
        else:
            used = {"hdop_warn": cfg.get("gps.hdop_warn"), **used}
        return self.result(finding, flagged, metrics=metrics, used=used)
