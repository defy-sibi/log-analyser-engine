from __future__ import annotations

from engine import windows as W
from engine.checks.base import Check, blank_share, blanks_note, err_rows, flag, is_blank, shown
from engine.models import CheckResult, FlightContext


class PowerCheck(Check):
    id = "power"
    title = "Power"
    required = [("POWR", "CTUN")]
    threshold_keys = ["power.vcc_range_warn", "power.brownout_alt_m"]
    signals = ["POWR.Vcc"]

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        flagged, notes, metrics = [], [], {}
        lim = cfg.value("power.vcc_range_warn")

        powr = ctx.table("POWR")
        m = W.mask(powr["t"], ctx.armed) if powr is not None else None
        blank = powr is not None and "Vcc" in powr.columns and is_blank(powr["Vcc"], m)
        if powr is not None and "Vcc" in powr.columns and not blank:
            vcc = powr["Vcc"][m] if m.any() else powr["Vcc"]
            rng = float(vcc.max() - vcc.min())
            metrics = {"vcc_min": (round(float(vcc.min()), 2), "V"),
                       "vcc_max": (round(float(vcc.max()), 2), "V"),
                       "vcc_range": (round(rng, 4), "V")}
            if rng > lim:
                lo_t = float(powr["t"][m][vcc.idxmin()]) if m.any() else float(powr["t"].iloc[0])
                flagged += flag([(max(0.0, lo_t - 2), lo_t + 2)], "warn",
                                f"board voltage varied {shown(rng, 2, lim)} V")
                notes.append(f"Board voltage varied by {shown(rng, 2, lim)} V (more than {lim:g} V), "
                             f"dipping to {vcc.min():.2f} V")

        ctun = ctx.table("CTUN")
        crashed = len(err_rows(ctx, 12)) > 0  # a logged crash explains an abrupt end
        if ctx.ended_armed and not crashed and ctun is not None and "Alt" in ctun.columns and len(ctun):
            last_alt = float(ctun["Alt"].iloc[-1])
            if last_alt > cfg.value("power.brownout_alt_m"):
                end = ctx.log.meta.duration_s
                flagged += flag([(max(0.0, end - 5), end)], "fail", "log stopped in the air")
                notes.insert(0, f"Log stopped at {last_alt:.0f} m while still armed: likely power loss"
                             + (", or the rest of the log is missing because the file is damaged" if ctx.log.damaged else ""))
                metrics["last_alt"] = (round(last_alt, 1), "m")

        if notes:
            finding = notes[0]
        elif "vcc_range" in metrics:
            finding = f"Board voltage steady ({shown(metrics['vcc_range'][0], 2, lim)} V range)"
        elif blank:
            finding = ("No sign of power loss in flight, but dips in board voltage couldn't be checked: those readings are "
                       "blank. Likely causes: this board doesn't measure its own voltage, or the log is damaged")
        else:
            finding = "No sign of power loss in flight (board voltage not logged)"
        if "vcc_range" in metrics:
            finding += blanks_note([], {"board voltage": blank_share(powr["Vcc"], m)})
        used = {"vcc_range_warn": cfg.get("power.vcc_range_warn"),
                "brownout_alt_m": cfg.get("power.brownout_alt_m")}
        signals = self.signals if powr is not None else ["CTUN.Alt"]
        return self.result(finding, flagged, metrics=metrics, used=used, signals=signals)
