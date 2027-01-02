from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import Check, blank_share, blanks_note, flag, fmt_t, is_blank, join
from engine.models import CheckResult, FlightContext


def channel_col(rcou, ch: int) -> str | None:
    for name in (f"C{ch}", f"Ch{ch}"):
        if name in rcou.columns:
            return name
    return None


class MotorCheck(Check):
    id = "motors"
    title = "Motor output"
    required = [("RCOU",)]
    threshold_keys = ["motors.pwm_min", "motors.pwm_max", "motors.sat_level", "motors.sat_min_s",
                      "motors.imbalance", "motors.min_steady_s"]

    @staticmethod
    def _active_outputs(rc, ctx: FlightContext) -> dict[int, str]:
        """Copter 3.x has no SERVOn_FUNCTION: motors are the first outputs that spin in flight."""
        fly = W.mask(rc["t"], ctx.flying)
        if not fly.any():
            return {}
        cols = {}
        for ch in range(1, 9):
            c = channel_col(rc, ch)
            if c is None or not float(np.nanmedian(rc[c][fly])) >= 1100:
                break
            cols[ch] = c
        return cols if len(cols) >= 3 else {}

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        rc = ctx.table("RCOU")
        cols = {m: channel_col(rc, ch) for m, ch in ctx.motor_channels.items()}
        cols = {m: c for m, c in cols.items() if c}
        assumed = False
        if not cols and "SERVO1_FUNCTION" not in ctx.log.params:
            cols, assumed = self._active_outputs(rc, ctx), True
        if not cols:
            return self.not_logged("Motor outputs not identified (no SERVOn_FUNCTION set to a motor)")
        label = "Output" if assumed else "Motor"
        fly = W.mask(rc["t"], ctx.flying)
        shares = {f"{label.lower()} {m}": blank_share(rc[c], fly) for m, c in cols.items()}
        blank = [f"{label.lower()} {m}" for m, c in cols.items() if is_blank(rc[c], fly)]
        cols = {m: c for m, c in cols.items() if f"{label.lower()} {m}" not in blank}
        if not cols:
            return self.all_blank("motor output entries", "a gap in the log, or the log is damaged",
                                  "Record another short flight to get this check.")
        lo = float(cfg.resolve("motors.pwm_min", ctx.log.params).value)
        hi = float(cfg.resolve("motors.pwm_max", ctx.log.params).value)
        if hi <= lo:
            lo, hi = 1000.0, 2000.0
        out = {m: np.clip((rc[c].to_numpy(dtype=float) - lo) / (hi - lo), 0, 1) for m, c in cols.items()}
        sat = cfg.value("motors.sat_level")
        flagged, metrics, notes = [], {}, []

        t = rc["t"].to_numpy()
        dt = np.diff(t, append=t[-1]) if t.size else t
        for m, o in out.items():
            at_max = (o >= sat) & fly
            ws = W.where(t, at_max, min_duration=cfg.value("motors.sat_min_s"))
            flagged += flag(ws, "fail", f"{label.lower()} {m} at maximum output")
            if ws:
                span = W.total(ws)
                # High-rate logs (PX4) can touch the limit on and off; report the real time at it.
                actual = float(np.sum(dt[at_max & W.mask(t, ws)]))
                if actual < 0.8 * span:
                    notes.append(f"{label} {m} hit maximum output repeatedly over {span:.1f} s from "
                                 f"{fmt_t(ws[0][0])} ({actual:.1f} s at the limit)")
                else:
                    notes.append(f"{label} {m} at maximum output for {span:.1f} s from {fmt_t(ws[0][0])}")
                metrics[f"m{m}_saturated"] = (round(min(actual, span), 1), "s")

        steady = W.mask(rc["t"], ctx.steady)
        imbalance_note = None
        if W.total(ctx.steady) >= cfg.value("motors.min_steady_s") and steady.any():
            means = {m: float(np.nanmean(o[steady])) for m, o in out.items() if np.isfinite(o[steady]).any()}
            avg = float(np.mean(list(means.values()))) if means else 0.0
            for m, v in means.items():
                metrics[f"m{m}_mean_output"] = (round(100 * v, 1), "%")
            if avg > 0:
                devs = {m: (v - avg) / avg for m, v in means.items()}
                m_worst = max(devs, key=lambda k: abs(devs[k]))
                metrics["max_deviation"] = (round(100 * abs(devs[m_worst]), 1), "%")
                if abs(devs[m_worst]) > cfg.value("motors.imbalance"):
                    word = "harder" if devs[m_worst] > 0 else "less"
                    imbalance_note = (f"{label} {m_worst} works {100 * abs(devs[m_worst]):.0f}% {word} "
                                      f"than the average in steady flight")
                    flagged += flag(ctx.steady, "warn", imbalance_note)
        else:
            metrics["steady_s"] = (round(W.total(ctx.steady), 1), "s")

        if assumed:
            metrics["motor_map_assumed"] = (len(cols), "outputs")
        if notes:
            finding = notes[0]
        elif imbalance_note:
            finding = imbalance_note
        elif "max_deviation" in metrics:
            finding = f"Motors balanced: within {max(1, round(metrics['max_deviation'][0]))}% of each other in steady flight"
        else:
            finding = f"No motor saturation; {self._no_balance(ctx)}"
        used = {"sat_level": cfg.get("motors.sat_level"), "imbalance": cfg.get("motors.imbalance")}
        if assumed:
            finding += f" (motors assumed on outputs 1-{len(cols)})"
        finding += blanks_note(blank, shares)
        lost = [n for n in range(1, 33) if f"SERVO{n}_FUNCTION" in ctx.log.unreadable_settings and channel_col(rc, n)]
        if lost:
            finding += (f". Output{'s' if len(lost) > 1 else ''} {join([str(n) for n in lost])} not judged: the setting that says "
                        "which motor it drives is unreadable")
        signals = [f"RCOU.{c}" for c in cols.values()]
        return self.result(finding, flagged, metrics=metrics, used=used, signals=signals)

    @staticmethod
    def _no_balance(ctx: FlightContext) -> str:
        """Steady flight is found from the tilt the drone was aiming for, so without that there's another reason."""
        att = ctx.table("ATT")
        if ctx.flying and (att is None or not {"DesRoll", "DesPitch"} <= set(att.columns)
                           or not (att["DesRoll"].notna() & att["DesPitch"].notna()).any()):
            return ("balance not judged, because the log doesn't say what tilt the drone was aiming for, so steady flight "
                    "can't be found")
        return "not enough steady flight to judge balance"
