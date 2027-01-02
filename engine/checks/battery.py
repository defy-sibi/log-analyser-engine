from __future__ import annotations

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
    primary,
    shown,
)
from engine.models import CheckResult, FlightContext
from engine.summary import armed_current, used_mah


class BatteryCheck(Check):
    id = "battery"
    title = "Battery"
    required = [("BAT",)]
    threshold_keys = ["battery.low_volt", "battery.cell_low_v", "battery.cell_full_v", "battery.min_s",
                      "battery.cell_dev_warn", "battery.temp_warn"]
    signals = ["BAT.Volt", "BAT.Curr", "BAT.CellMin", "BAT.CellMax"]

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        b = primary(ctx.table("BAT"), "Inst")
        armed = W.mask(b["t"], ctx.armed)
        if "Volt" in b.columns and is_blank(b["Volt"], armed):
            return self._no_voltage(ctx)
        if "Volt" not in b.columns or float(b["Volt"].max()) <= 0:
            return self.not_logged("No battery voltage logged (battery monitor not set up)")
        volt = (b["Volt"][armed] if armed.any() else b["Volt"]).dropna()
        start_v = float(volt.iloc[0])

        used_low = cfg.resolve("battery.low_volt", ctx.log.params)
        cells = None
        if used_low.source == "log_param":
            low = float(used_low.value)
        else:
            cells = max(1, round(start_v / cfg.value("battery.cell_full_v")))
            logged = int(b["Cells"].max()) if "Cells" in b.columns and b["Cells"].notna().any() else 0  # PX4 states it
            if logged > 0 and 3.0 <= start_v / logged <= 4.45:  # trust it only if it fits the voltage
                cells = logged
            configured = next((int(v) for k in ("BAT1_N_CELLS", "BAT_N_CELLS")
                               if (v := ctx.log.params.get(k)) and v > 0), 0)
            if configured:
                if not 3.0 <= start_v / configured <= 4.45:
                    win = ctx.armed or [(float(b["t"].iloc[0]), float(b["t"].iloc[-1]))]
                    finding = (f"Battery reading doesn't fit the configured {configured}-cell pack ({start_v:.1f} V "
                               f"at arming = {start_v / configured:.2f} V per cell): the cell count or the voltage "
                               "calibration is wrong, so the autopilot's battery % and low-battery failsafe can't be "
                               "trusted. Low-voltage checks skipped.")
                    return self.result(finding, flag(win, "warn", "battery voltage calibration"),
                                       metrics={"start_v": (round(start_v, 2), "V"), "cells_configured": (configured, "count")})
                cells = configured
            low = cells * cfg.value("battery.cell_low_v")

        limit = f"{low:.{1 if abs(low - round(low, 1)) < 0.005 else 2}f} V"
        flagged, notes = [], []
        ws = W.where(b["t"], (b["Volt"] < low) & armed, min_duration=cfg.value("battery.min_s"))
        flagged += flag(ws, "warn", f"voltage under {limit}")
        min_v = float(volt.min())
        lowest = f"{shown(min_v, 1, low)} V"
        if ws:
            per_cell = f" ({min_v / cells:.2f} V per cell)" if cells else ""
            notes.append(f"Dropped to {lowest}{per_cell} under load at {fmt_t(ws[0][0])}")
        used_extra = self._pack_health(ctx, b, armed, flagged, notes)
        fs = err_rows(ctx, 6, {1})
        if not len(fs):
            fs = err_rows(ctx, 110, {7, 28})  # DJI: critically low voltage, forced landing
        if len(fs):
            flagged += flag(event_windows(fs["t"]), "fail", "battery failsafe")
            notes.insert(0, f"Battery failsafe at {fmt_t(float(fs['t'].iloc[0]))}, minimum {lowest}")

        metrics = {"start_v": (round(start_v, 2), "V"), "min_v": (round(min_v, 2), "V")}
        # Without a current sensor ArduPilot leaves these blank: show them only when something was measured.
        curr, used_total = armed_current(b, armed), used_mah(b, armed)
        backwards = curr is not None and curr.max() <= 0 and curr.min() < 0  # a flying drone always draws current
        if curr is not None and not backwards:
            metrics["max_current"] = (round(float(curr.max()), 1), "A")
        if used_total is not None:
            metrics["used_mah"] = (used_total, "mAh")
        if cells:
            metrics["cells_estimated"] = (cells, "count")
        for col, name, unit, fn in (("CellDev", "max_cell_difference", "V", "max"), ("Temp", "max_temperature", "degC", "max"),
                                    ("Cycles", "charge_cycles", "count", "max"), ("Health", "battery_health", "%", "min")):
            if col in b.columns and b[col].notna().any():
                metrics[name] = (round(float(getattr(b[col], fn)()), 3 if unit == "V" else 1), unit)
        if "Packs" in b.columns and b["Packs"].max() > 1:
            metrics["packs"] = (int(b["Packs"].max()), "count")
        if notes:
            finding = "; ".join(notes[:2] if used_extra else notes[:1])
        elif ((b["Volt"] < low) & armed).any():
            finding = (f"Healthy: {start_v:.1f} V at arming, with brief dips to {lowest} (never under {limit} for "
                       f"{cfg.value('battery.min_s'):g} s or longer)")
        else:
            finding = f"Healthy: {start_v:.1f} V at arming, lowest {lowest} (limit {limit})"
        finding += blanks_note([], {"battery voltage": blank_share(b["Volt"], armed)})
        if backwards:
            finding += (f". Current not judged: the sensor {'reads below' if curr.max() < 0 else 'never reads above'} zero the "
                        "whole flight. Check its wiring and calibration")
        used = {"low_volt": used_low} if cells is None else {"cell_low_v": cfg.get("battery.cell_low_v")}
        return self.result(finding, flagged, metrics=metrics, used={**used, **used_extra})

    def _no_voltage(self, ctx: FlightContext) -> CheckResult:
        fs = err_rows(ctx, 6, {1})
        if not len(fs):
            fs = err_rows(ctx, 110, {7, 28})
        if len(fs):  # the drone itself reported a low battery, so that still counts
            return self.result(f"Battery failsafe at {fmt_t(float(fs['t'].iloc[0]))}. How low it went isn't known: the "
                               "voltage readings are blank", flag(event_windows(fs["t"]), "fail", "battery failsafe"))
        return self.all_blank(
            "battery entries", "the battery monitor isn't connected or set up, or the log is damaged",
            "Check that your ground station shows the battery voltage before the next flight. Without it, the drone "
            "can't warn you about a low battery either.")

    @staticmethod
    def _pack_health(ctx: FlightContext, b, armed, flagged: list, notes: list) -> dict:
        """Cell balance and temperature, for logs whose battery reports them (DJI)."""
        used, cfg = {}, ctx.cfg
        for col, key, what, text in (
            ("CellDev", "battery.cell_dev_warn", "cells {:g} V apart or more", "cells drifted {:.2f} V apart at {}"),
            ("Temp", "battery.temp_warn", "battery at {:g} degC or more", "battery reached {:.0f} degC at {}"),
        ):
            if col not in b.columns:
                continue
            lim = cfg.value(key)
            used[key.split(".")[1]] = cfg.get(key)
            ws = W.where(b["t"], (b[col] >= lim) & armed, min_duration=cfg.value("battery.min_s"))
            if ws:
                flagged += flag(ws, "warn", what.format(lim))
                note = text.format(float(b[col][W.mask(b["t"], ws)].max()), fmt_t(ws[0][0]))
                notes.append(note if notes else note[0].upper() + note[1:])
        return used
