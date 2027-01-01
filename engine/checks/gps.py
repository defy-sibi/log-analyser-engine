from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import (
    Check,
    blank_share,
    blanks_note,
    err_rows,
    event_windows,
    flag,
    fmt_t,
    is_blank,
    join,
    primary,
    shown,
)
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
        named = {"NSats": "satellite count", "HDop": "HDop", "Level": "signal level"}
        shares = {named[c]: blank_share(g[c], armed) for c in named if c in g.columns}
        blank = [c for c in named if c in g.columns and is_blank(g[c], armed)]
        nothing_left = bool(blank) and len(blank) == len(shares)
        g = g.drop(columns=blank)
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
                metrics["min_sats"] = (int(np.nanmin(g["NSats"][armed])), "count")
            if "HDop" in g.columns:
                metrics["max_hdop"] = (round(float(g["HDop"][armed].max()), 2), "hdop")
                metrics["median_hdop"] = (round(float(np.nanmedian(g["HDop"][armed])), 2), "hdop")
            if "Level" in g.columns:
                metrics["min_signal_level"] = (int(np.nanmin(g["Level"][armed])), "of 5")
        if notes:
            finding = notes[0][0].upper() + notes[0][1:]
            if len(notes) > 1:
                finding += f"; {notes[1]}"
        elif metrics:
            parts, brief = [], []  # brief: past its limit, but never for long enough to warn
            if "min_sats" in metrics:
                n = metrics["min_sats"][0]
                if n < sats_lim:
                    brief.append(f"satellites briefly dropped to {n} (never below {sats_lim:g} for {min_s:g} s or longer)")
                else:
                    parts.append(f"at least {n} satellites")
            if "max_hdop" in metrics:
                worst = float(g["HDop"][armed].max())
                if worst > hdop_lim:
                    brief.append(f"HDop briefly rose to {shown(worst, 1, hdop_lim)} (never above {hdop_lim:g} for {min_s:g} s or longer)")
                else:
                    parts.append(f"HDop at most {shown(metrics['max_hdop'][0], 1, hdop_lim)}")
            if "min_signal_level" in metrics:
                level = metrics["min_signal_level"][0]
                if level < cfg.value("gps.level_warn"):
                    brief.append(f"signal level briefly dropped to {level} of 5 (never below {cfg.value('gps.level_warn'):g} for "
                                 f"{min_s:g} s or longer)")
                else:
                    parts.append(f"signal level {'' if level == 5 else 'at least '}{level} of 5")
            finding = ("Healthy: " + join(parts + brief)) if parts or brief else "GPS healthy"
        elif nothing_left:
            return self.all_blank(
                "GPS entries", "the GPS receiver wasn't sending data, or the log is damaged",
                "Check the GPS cable and that the receiver gets a fix on the ground, then record another flight.")
        elif not armed.any():
            return self.not_logged("The GPS entries stop outside the flight: there are none from while the drone was armed, "
                                   "so there was nothing to judge. Likely causes: the GPS lost power or its cable came loose, "
                                   "or the log is damaged. Check the GPS connection, then record another flight.")
        else:
            return self.not_logged("The GPS entries have no satellite count or accuracy, so GPS quality couldn't be judged. "
                                   "This autopilot version may not log them.")
        finding += blanks_note([named[c] for c in blank], shares)
        used = {"sats_warn": sats_used}
        if "Level" in g.columns:
            used["level_warn"] = cfg.get("gps.level_warn")
        else:
            used = {"hdop_warn": cfg.get("gps.hdop_warn"), **used}
        return self.result(finding, flagged, metrics=metrics, used=used)
