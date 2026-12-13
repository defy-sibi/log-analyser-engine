from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import Check, flag, fmt_t, primary
from engine.models import CheckResult, FlightContext

AXES = ("VibeX", "VibeY", "VibeZ", "Vibe")  # Vibe: PX4's single accel_vibration_metric


def _name(axis: str) -> str:
    return "Vibration" if axis == "Vibe" else f"{axis[-1]} axis"


def clip_counters(vibe) -> list[tuple[np.ndarray, np.ndarray]]:
    """(t, cumulative count) per accelerometer, whichever layout the firmware logs.

    Copter 4.x logs one VIBE row per IMU with a single `Clip`; older firmware logs Clip0..Clip2.
    """
    if "Clip" in vibe.columns and "IMU" in vibe.columns:
        return [(g["t"].to_numpy(), g["Clip"].to_numpy()) for _, g in vibe.groupby("IMU")]
    if "Clip" in vibe.columns:
        return [(vibe["t"].to_numpy(), vibe["Clip"].to_numpy())]
    return [(vibe["t"].to_numpy(), vibe[c].to_numpy()) for c in ("Clip0", "Clip1", "Clip2")
            if c in vibe.columns]


class VibrationCheck(Check):
    id = "vibration"
    title = "Vibration"
    required = [("VIBE",)]
    threshold_keys = ["vibration.warn_ms2", "vibration.fail_ms2", "vibration.min_s",
                      "vibration.clip_fail", "vibration.clip_rising_share"]
    signals = ["VIBE.VibeX", "VIBE.VibeY", "VIBE.VibeZ"]

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        raw = ctx.table("VIBE")
        v = primary(raw, "IMU")
        span = ctx.flying or ctx.armed
        in_span = W.mask(v["t"], span)
        warn, fail, min_s = (cfg.value("vibration.warn_ms2"), cfg.value("vibration.fail_ms2"),
                             cfg.value("vibration.min_s"))
        flagged, metrics, peaks = [], {}, {}
        for axis in AXES:
            if axis not in v.columns:
                continue
            vals = v[axis].to_numpy()
            peaks[axis] = float(np.max(vals[in_span])) if in_span.any() else 0.0
            metrics["max_level" if axis == "Vibe" else f"max_{axis[-1].lower()}"] = (round(peaks[axis], 1), "m/s/s")
            fw = W.where(v["t"], (vals > fail) & in_span, min_duration=min_s)
            ww = W.where(v["t"], (vals > warn) & in_span, min_duration=min_s)
            inside_fail = [w for w in ww if not any(f[0] <= w[0] and w[1] <= f[1] for f in fw)]
            flagged += flag(fw, "fail", f"{_name(axis)} above {fail:g} m/s/s")
            flagged += flag(inside_fail, "warn", f"{_name(axis)} above {warn:g} m/s/s")
        level_flags = list(flagged)
        axis_time = W.total([(f.start_s, f.end_s) for f in level_flags])

        # Clipping: cumulative counters, one per accelerometer.
        counters = clip_counters(raw)
        clips = int(sum(max(0.0, float(c.max() - c.min())) for _, c in counters if c.size))
        metrics["clips_total"] = (clips, "count")
        clip_note = ", no clipping"
        if clips > 0:
            inc_t = np.concatenate([t[1:][np.diff(c) > 0] for t, c in counters if c.size > 1])
            fly_minutes = max(1, int(np.ceil(W.total(span) / 60)))
            minutes_with = len({int(x // 60) for x in inc_t[W.mask(inc_t, span)]})
            rising = minutes_with / fly_minutes > cfg.value("vibration.clip_rising_share")
            if clips > cfg.value("vibration.clip_fail") or rising:
                if inc_t.size:
                    flagged += flag([(float(inc_t.min()), float(inc_t.max()) + 0.1)], "fail",
                                    f"{clips} accelerometer clips")
                clip_note = f"; {clips} clipping events" + (" through the flight" if rising else "")
            else:
                clip_note = f"; {clips} clips, within normal for hard landings"

        worst_axis = max(peaks, key=peaks.get) if peaks else None
        nd = 1 if warn < 10 else 0  # PX4 levels are single digits
        if worst_axis and peaks[worst_axis] > warn and level_flags:
            first = min(f.start_s for f in level_flags)
            finding = (f"{_name(worst_axis)} peaked at {peaks[worst_axis]:.{nd}f} m/s/s, above {warn:g} "
                       f"for {axis_time:.0f} s from {fmt_t(first)}{clip_note}")
        elif worst_axis and peaks[worst_axis] > warn:
            where = "" if worst_axis == "Vibe" else f" on {worst_axis[-1]}"
            finding = (f"Brief spikes to {peaks[worst_axis]:.{nd}f} m/s/s{where}, never above "
                       f"{warn:g} for {min_s:g} s or longer{clip_note}")
        elif worst_axis:
            what = "Vibration level" if worst_axis == "Vibe" else "All axes"
            finding = f"{what} under {warn:g} m/s/s (peak {peaks[worst_axis]:.{nd}f}){clip_note}"
        elif counters:
            finding = f"Vibration level not judged for this firmware{clip_note}"
        else:
            finding = "Vibration fields not found in the log"
        used = {k.split(".")[1]: cfg.get(k) for k in
                ("vibration.warn_ms2", "vibration.fail_ms2", "vibration.clip_fail")}
        return self.result(finding, flagged, metrics=metrics, used=used,
                           signals=[f"VIBE.{a}" for a in peaks])
