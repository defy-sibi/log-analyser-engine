from __future__ import annotations

from engine import windows as W
from engine.checks.base import Check, err_rows, event_windows, flag, fmt_t, primary
from engine.models import CheckResult, FlightContext


class BatteryCheck(Check):
    id = "battery"
    title = "Battery"
    required = [("BAT",)]
    threshold_keys = ["battery.low_volt", "battery.cell_low_v", "battery.cell_full_v", "battery.min_s"]
    signals = ["BAT.Volt", "BAT.Curr"]

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        b = primary(ctx.table("BAT"), "Inst")
        if "Volt" not in b.columns or float(b["Volt"].max()) <= 0:
            return self.not_logged("No battery voltage logged (battery monitor not set up)")
        armed = W.mask(b["t"], ctx.armed)
        volt = b["Volt"][armed] if armed.any() else b["Volt"]
        start_v = float(volt.iloc[0])

        used_low = cfg.resolve("battery.low_volt", ctx.log.params)
        cells = None
        if used_low.source == "log_param":
            low = float(used_low.value)
        else:
            cells = max(1, round(start_v / cfg.value("battery.cell_full_v")))
            logged = int(b["Cells"].max()) if "Cells" in b.columns and len(b) else 0  # PX4 states it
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

        flagged, notes = [], []
        ws = W.where(b["t"], (b["Volt"] < low) & armed, min_duration=cfg.value("battery.min_s"))
        flagged += flag(ws, "warn", f"voltage under {low:.1f} V")
        min_v = float(volt.min())
        if ws:
            per_cell = f" ({min_v / cells:.2f} V per cell)" if cells else ""
            notes.append(f"Dropped to {min_v:.1f} V{per_cell} under load at {fmt_t(ws[0][0])}")
        fs = err_rows(ctx, 6, {1})
        if len(fs):
            flagged += flag(event_windows(fs["t"]), "fail", "battery failsafe")
            notes.insert(0, f"Battery failsafe at {fmt_t(float(fs['t'].iloc[0]))}, minimum {min_v:.1f} V")

        metrics = {"start_v": (round(start_v, 2), "V"), "min_v": (round(min_v, 2), "V")}
        if "Curr" in b.columns:
            metrics["max_current"] = (round(float(b["Curr"][armed].max() if armed.any() else b["Curr"].max()), 1), "A")
        if "CurrTot" in b.columns and len(b) >= 2:
            metrics["used_mah"] = (round(float(b["CurrTot"].iloc[-1] - b["CurrTot"].iloc[0])), "mAh")
        if cells:
            metrics["cells_estimated"] = (cells, "count")
        finding = notes[0] if notes else (
            f"Healthy: {start_v:.1f} V at arming, lowest {min_v:.1f} V (limit {low:.1f} V)")
        used = {"low_volt": used_low} if cells is None else {"cell_low_v": cfg.get("battery.cell_low_v")}
        return self.result(finding, flagged, metrics=metrics, used=used)
