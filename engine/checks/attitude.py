from __future__ import annotations

import numpy as np

from engine import windows as W
from engine.checks.base import Check, blanks_note, flag, fmt_t, shown
from engine.models import CheckResult, FlightContext


class AttitudeCheck(Check):
    id = "attitude"
    title = "Attitude tracking"
    required = [("ATT",)]
    threshold_keys = ["attitude.warn_deg", "attitude.warn_min_s", "attitude.fail_deg", "attitude.fail_min_s",
                      "attitude.merge_gap_s"]
    signals = ["ATT.DesRoll", "ATT.Roll", "ATT.DesPitch", "ATT.Pitch"]

    def run(self, ctx: FlightContext) -> CheckResult:
        cfg = ctx.cfg
        a = ctx.table("ATT")
        if not ctx.flying:
            return self.not_logged("Not enough flight above 1 m to judge attitude tracking")
        fly = W.mask(a["t"], ctx.flying)
        warn, fail = cfg.value("attitude.warn_deg"), cfg.value("attitude.fail_deg")
        flagged, metrics, first_fail, blank = [], {}, None, []
        for axis in ("Roll", "Pitch"):
            des = f"Des{axis}"
            if des not in a.columns or axis not in a.columns:
                continue
            # A target is blank whenever the pilot commands a turn rate instead (Acro), so any readings at all will do.
            if not (a[des].notna() & a[axis].notna())[fly].any():
                blank.append(axis.lower())
                continue
            err = np.abs(a[des].to_numpy() - a[axis].to_numpy())
            gap = cfg.value("attitude.merge_gap_s")
            fw = W.where(a["t"], (err > fail) & fly, min_duration=cfg.value("attitude.fail_min_s"), merge_gap=gap)
            ww = W.where(a["t"], (err > warn) & fly, min_duration=cfg.value("attitude.warn_min_s"), merge_gap=gap)
            ww = [w for w in ww if not any(f[0] <= w[0] and w[1] <= f[1] for f in fw)]
            flagged += flag(fw, "fail", f"{axis.lower()} off by more than {fail:g}°")
            flagged += flag(ww, "warn", f"{axis.lower()} off by more than {warn:g}°")
            e = err[fly]
            e = e[np.isfinite(e)]  # no setpoint logged at those samples (e.g. rate-only modes)
            if e.size:
                metrics[f"max_err_{axis.lower()}"] = (round(float(e.max()), 1), "deg")
                metrics[f"rms_err_{axis.lower()}"] = (round(float(np.sqrt(np.mean(e ** 2))), 2), "deg")
            for s, _ in fw:
                if first_fail is None or s < first_fail[0]:
                    peak = float(err[W.mask(a["t"], [(s, s + 2)])].max())
                    first_fail = (s, axis.lower(), peak)

        if not metrics:
            return self._nothing_to_compare(a, fly, blank)
        if first_fail:
            s, axis, peak = first_fail
            finding = f"{axis.capitalize()} stopped following the command at {fmt_t(s)} ({peak:.0f}° off)"
        elif any(f.severity == "warn" for f in flagged):
            f = min(flagged, key=lambda x: x.start_s)
            finding = f"Tracking error above {warn:g}° at {fmt_t(f.start_s)} ({f.note})"
        else:
            worst = max((v[0] for k, v in metrics.items() if k.startswith("max_err")), default=0.0)
            who = "Roll and pitch" if len(metrics) > 2 else "Roll" if "max_err_roll" in metrics else "Pitch"
            if worst > warn:
                finding = (f"{who} followed the commands, apart from brief errors of up to {shown(worst, 0, warn)}° (never over "
                           f"{warn:g}° for {cfg.value('attitude.warn_min_s'):g} s or longer)")
            else:
                finding = f"{who} followed the commands (max error {shown(worst, 0, warn)}°)"
        finding += blanks_note(blank, {})
        used = {"warn_deg": cfg.get("attitude.warn_deg"), "fail_deg": cfg.get("attitude.fail_deg")}
        return self.result(finding, flagged, metrics=metrics, used=used)

    def _nothing_to_compare(self, a, fly, blank: list[str]) -> CheckResult:
        if not fly.any():
            return self.not_logged("There are no tilt entries from while the drone was flying, so there was nothing to judge. "
                                   "Likely cause: a gap in the log, or a damaged log. Record another flight.")
        if not blank:
            return self.not_logged("The log doesn't record the tilt the drone was aiming for, so it can't be compared with "
                                   "the actual tilt. If your autopilot has a setting to log attitude setpoints, turn it on and record another flight.")
        if a[[c for c in ("Roll", "Pitch") if c in a.columns]][fly].notna().to_numpy().any():
            return self.not_logged("The log has the drone's actual tilt, but the tilt it was aiming for is blank, so the two "
                                   "can't be compared. This is normal if the whole flight was in a mode like Acro, where the "
                                   "pilot sets turn rates, not angles. To get this check, fly part of a flight in a "
                                   "self-levelling mode such as Loiter, AltHold or Position.")
        return self.all_blank("tilt entries", "the autopilot had no tilt estimate, or the log is damaged",
                              "Record another flight. If it's blank again, have the autopilot's sensors checked before "
                              "relying on it.")
