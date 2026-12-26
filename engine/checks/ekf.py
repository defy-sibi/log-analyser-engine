from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import Check, err_rows, event_windows, flag, fmt_t
from engine.models import CheckResult, FlightContext

VARIANCES = {"SV": "velocity", "SP": "position", "SM": "compass"}
PX4_RATIOS = {"SV": "velocity", "SP": "position", "SH": "height", "SM": "heading"}


def core0(df):
    if df is not None and "C" in df.columns:
        return df[df["C"] == df["C"].min()].reset_index(drop=True)
    return df


class EkfCheck(Check):
    id = "ekf"
    title = "Estimator (EKF)"
    required = [("XKF4", "NKF4", "EKF4")]
    threshold_keys = ["ekf.variance", "ekf.warn_min_s", "ekf.fail_min_s", "ekf.leans_deg", "ekf.leans_min_s"]

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        pre = ctx.log.meta.ekf_msg or next(p for p in ("XKF", "NKF", "EKF") if ctx.table(f"{p}4") is not None)
        k4 = core0(ctx.table(f"{pre}4"))
        if "SM" not in k4.columns and {"SMX", "SMY", "SMZ"} <= set(k4.columns):
            k4 = k4.assign(SM=k4[["SMX", "SMY", "SMZ"]].max(axis=1))
        thr_used = cfg.resolve("ekf.variance", ctx.log.params)
        thr = float(thr_used.value)
        px4 = ctx.log.meta.autopilot == "PX4"
        names, word = (PX4_RATIOS, "test ratio") if px4 else (VARIANCES, "variance")
        armed = W.mask(k4["t"], ctx.armed)
        span = armed if armed.any() else np.ones(len(k4), bool)
        # PX4 logs NaN for a test ratio whose sensor isn't fused (e.g. velocity/position with no GPS).
        unused = [k for k in names if k in k4.columns and not k4[k][span].notna().any()]
        used_keys = [k for k in names if k in k4.columns and k not in unused]
        over = {k: (k4[k].to_numpy() > thr) & armed for k in used_keys}
        flagged, notes, metrics = [], [], {}

        if over:
            count = np.sum(np.vstack(list(over.values())), axis=0)
            fail_w = W.where(k4["t"], count >= 2, min_duration=cfg.value("ekf.fail_min_s"))
            flagged += flag(fail_w, "fail", f"two {word}s above {thr:g}")
            if fail_w:
                notes.append(f"two EKF {word}s above {thr:g} for {W.total(fail_w):.1f} s at {fmt_t(fail_w[0][0])}")
            for k, m in over.items():
                ws = W.where(k4["t"], m, min_duration=cfg.value("ekf.warn_min_s"))
                ws = [w for w in ws if not any(f[0] <= w[0] and w[1] <= f[1] for f in fail_w)]
                flagged += flag(ws, "warn", f"{names[k]} {word} above {thr:g}")
                if ws and not fail_w:
                    notes.append(f"{names[k]} {word} above {thr:g} for {W.total(ws):.1f} s")
            for k in over:
                metrics[f"max_{k.lower()}"] = (round(float(k4[k][span].max()), 2), "ratio")

        for subsys, codes, sev, text in ((16, {2}, "fail", "EKF filter fault" if px4 else "EKF bad variance"),
                                         (17, {1}, "fail", "EKF failsafe"),
                                         (24, None, "warn", "EKF lane switch")):
            rows = err_rows(ctx, subsys, codes)
            if len(rows):
                flagged += flag(event_windows(rows["t"]), sev, text)
                notes.insert(0 if sev == "fail" else len(notes),
                             f"{text} at {fmt_t(float(rows['t'].iloc[0]))}")

        # "The leans": the secondary attitude estimate disagrees with the EKF.
        ahr = ctx.table("AHR2")
        k1 = core0(ctx.table(f"{pre}1"))
        signals = [f"{pre}4.{k}" for k in used_keys]
        if ahr is not None and k1 is not None and "Roll" in ahr.columns and "Roll" in k1.columns:
            ekf_roll = np.interp(ahr["t"], k1["t"], k1["Roll"])
            diff = np.abs((ahr["Roll"].to_numpy() - ekf_roll + 180) % 360 - 180)
            span = W.mask(ahr["t"], ctx.flying or ctx.armed)
            leans = W.where(ahr["t"], (diff > cfg.value("ekf.leans_deg")) & span,
                            min_duration=cfg.value("ekf.leans_min_s"))
            flagged += flag(leans, "warn", "attitude estimates disagree")
            if leans:
                notes.append(f"AHRS and EKF roll differ by up to {diff[span].max():.0f}°")
            if span.any():
                metrics["max_roll_disagreement"] = (round(float(diff[span].max()), 1), "deg")

        if notes:
            finding = notes[0][0].upper() + notes[0][1:]
        else:
            peak = max((v[0] for v in metrics.values() if v[1] == "ratio"), default=0)
            finding = f"Healthy: {word}s peaked at {peak:.2f}, threshold {thr:g}"
        if unused:
            finding += f"; {' and '.join(names[k] for k in unused)} not fused (no GPS or other aiding)"
        return self.result(finding, flagged, metrics=metrics, used={word.replace(" ", "_"): thr_used}, signals=signals)
