from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import Check, blank_share, blanks_note, flag, fmt_t, is_blank, join, primary, shown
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
        flagged, metrics, peaks, blank, shares, over = [], {}, {}, [], {}, {}
        for axis in AXES:
            if axis not in v.columns:
                continue
            vals = v[axis].to_numpy()
            shares[_name(axis)] = blank_share(vals, in_span)
            if is_blank(vals, in_span):
                blank.append(_name(axis))
                continue
            usable = vals[in_span & np.isfinite(vals)]
            peaks[axis] = float(usable.max()) if usable.size else 0.0
            metrics["max_level" if axis == "Vibe" else f"max_{axis[-1].lower()}"] = (round(peaks[axis], 1), "m/s/s")
            fw = W.where(v["t"], (vals > fail) & in_span, min_duration=min_s)
            ww = W.where(v["t"], (vals > warn) & in_span, min_duration=min_s)
            inside_fail = [w for w in ww if not any(f[0] <= w[0] and w[1] <= f[1] for f in fw)]
            flagged += flag(fw, "fail", f"{_name(axis)} above {fail:g} m/s/s")
            flagged += flag(inside_fail, "warn", f"{_name(axis)} above {warn:g} m/s/s")
            over[axis] = W.total(W.union(fw + ww))
        level_flags = list(flagged)

        # Clipping: cumulative counters, one per accelerometer.
        counters = [(t[np.isfinite(c)], c[np.isfinite(c)]) for t, c in clip_counters(raw)]
        counters = [(t, c) for t, c in counters if c.size]
        clips = int(sum(max(0.0, float(c.max() - c.min())) for _, c in counters if c.size))
        if counters:
            metrics["clips_total"] = (clips, "count")
        clip_note = ", no clipping" if counters else ""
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
            own = [f.start_s for f in level_flags if f.note.startswith(_name(worst_axis))]
            first = min(own or [f.start_s for f in level_flags])
            over_s = over[worst_axis] or W.total(W.union([(f.start_s, f.end_s) for f in level_flags]))
            finding = (f"{_name(worst_axis)} peaked at {shown(peaks[worst_axis], nd, warn)} m/s/s, above {warn:g} "
                       f"for {over_s:.0f} s from {fmt_t(first)}{clip_note}")
        elif worst_axis and peaks[worst_axis] > warn:
            where = "" if worst_axis == "Vibe" else f" on {worst_axis[-1]}"
            finding = (f"Brief spikes to {shown(peaks[worst_axis], nd, warn)} m/s/s{where}, never above "
                       f"{warn:g} for {min_s:g} s or longer{clip_note}")
        elif worst_axis:
            what = "Vibration level" if worst_axis == "Vibe" else join([_name(a) for a in peaks]) if blank else "All axes"
            finding = f"{what} under {warn:g} m/s/s (peak {shown(peaks[worst_axis], nd, warn)}){clip_note}"
        elif blank and not flagged:
            return self.all_blank(
                "vibration entries", "the vibration sensor wasn't reporting, or the log is damaged",
                "Record another short flight. If it's blank again, have the autopilot's accelerometers checked before "
                "relying on it." + (" Clipping was logged and stayed normal." if counters else ""))
        elif blank:
            finding = f"{clips} accelerometer clipping events. Vibration level not judged: its readings are blank"
        elif counters:
            finding = f"Vibration level not judged for this firmware{clip_note}"
        else:
            finding = "Vibration fields not found in the log"
        if peaks:
            finding += blanks_note(blank, shares)
        used = {k.split(".")[1]: cfg.get(k) for k in
                ("vibration.warn_ms2", "vibration.fail_ms2", "vibration.clip_fail")}
        return self.result(finding, flagged, metrics=metrics, used=used,
                           signals=[f"VIBE.{a}" for a in peaks])
