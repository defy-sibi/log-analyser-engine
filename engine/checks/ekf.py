from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import Check, blank_share, blanks_note, err_rows, event_windows, flag, fmt_t, join, shown
from engine.models import CheckResult, FlightContext

VARIANCES = {"SV": "velocity", "SP": "position", "SH": "height", "SM": "compass"}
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
            # ArduPilot's own EKF failsafe never counts height, so there it can only warn.
            counted = [m for k, m in over.items() if px4 or k != "SH"]
            count = np.sum(np.vstack(counted), axis=0) if counted else np.zeros(len(k4))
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
                seen = k4[k][span]
                seen = seen[np.isfinite(seen)]  # PX4 can log infinity for a moment: it counts above, but isn't a peak to quote
                if len(seen):
                    metrics[f"max_{k.lower()}"] = (round(float(seen.max()), 4), "ratio")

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
            ahr, k1 = ahr.dropna(subset=["Roll"]), k1.dropna(subset=["Roll"])
        if ahr is not None and k1 is not None and "Roll" in ahr.columns and "Roll" in k1.columns and len(ahr) and len(k1):
            ekf_roll = np.interp(ahr["t"], k1["t"], k1["Roll"])
            diff = np.abs((ahr["Roll"].to_numpy() - ekf_roll + 180) % 360 - 180)
            air = W.mask(ahr["t"], ctx.flying or ctx.armed)
            leans = W.where(ahr["t"], (diff > cfg.value("ekf.leans_deg")) & air,
                            min_duration=cfg.value("ekf.leans_min_s"))
            flagged += flag(leans, "warn", "attitude estimates disagree")
            if leans:
                notes.append(f"AHRS and EKF roll differ by up to {diff[air].max():.0f}°")
            if air.any():
                metrics["max_roll_disagreement"] = (round(float(diff[air].max()), 1), "deg")

        if notes:
            finding = notes[0][0].upper() + notes[0][1:]
        elif not used_keys:
            return self._nothing_to_judge(px4, bool(unused), word)
        else:
            peak = max((v[0] for v in metrics.values() if v[1] == "ratio"), default=0)
            if any(m.any() for m in over.values()):
                # Infinity is over the limit too, but it isn't a peak to quote.
                spikes = f"peaks of up to {shown(peak, 2, thr)}" if peak > thr else "spikes"
                finding = (f"Healthy: {word}s stayed within the threshold apart from brief {spikes} (never above {thr:g} for "
                           f"{cfg.value('ekf.warn_min_s'):g} s or longer)")
            else:
                finding = f"Healthy: {word}s peaked at {shown(peak, 2, thr)}, threshold {thr:g}"
        if unused and px4:
            finding += f"; {' and '.join(names[k] for k in unused)} not fused (no GPS or other aiding)"
        elif not px4:
            shares = {f"{names[k]} {word}": blank_share(k4[k], span) for k in used_keys}
            finding += blanks_note([f"{join([names[k] for k in unused])} {word}"] if unused else [], shares)
        return self.result(finding, flagged, metrics=metrics, used={word.replace(" ", "_"): thr_used}, signals=signals)

    def _nothing_to_judge(self, px4: bool, blank: bool, word: str) -> CheckResult:
        if not blank:
            return self.not_logged(f"The estimator entries have no {word}s, so there was nothing to judge. This autopilot "
                                   "version may not log them.")
        if px4:
            return self.not_logged("The estimator had no GPS, compass or height readings to compare itself with, so there was "
                                   "nothing to judge. This is normal indoors with those sensors turned off. If they should have "
                                   "been on, check their connections and settings before the next flight.")
        return self.all_blank("estimator entries", "the estimator never started, or the log is damaged",
                              "Check for EKF warnings in your ground station before the next flight, then record another log.")
