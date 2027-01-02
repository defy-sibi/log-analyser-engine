from __future__ import annotations

from engine.checks.base import Check, event_windows, flag, fmt_t
from engine.errcodes import FAIL_SUBSYSTEMS, describe_err
from engine.models import CheckResult, FlightContext

# Subsystems another check owns, so one problem doesn't fail two cards.
OWNED_ELSEWHERE = {11, 16, 17, 24}  # GPS check, EKF check


class FailsafeCheck(Check):
    id = "failsafes"
    title = "Events and failsafes"
    required = []  # no ERR messages means no errors were logged
    signals = []

    def run(self, ctx: FlightContext) -> CheckResult:
        err, lost = ctx.table("ERR"), ctx.log.unreadable_errors
        if lost and err is None:
            return self.not_logged(f"The drone reported {lost} error{'s' if lost > 1 else ''}, but the codes saying what went "
                                   "wrong are blank, so this can't be called a pass. Likely cause: the log is damaged. Check "
                                   "the messages in your ground station from this flight.")
        if "ERR" in ctx.log.unreadable_tables or (err is not None and not {"Subsys", "ECode"} <= set(err.columns)):
            return self.not_logged("The drone reported at least one error, but that section of the log is damaged and couldn't "
                                   "be read, so this can't be called a pass. Check the messages in your ground station from "
                                   "this flight.")
        if err is None:
            return self.result("No errors or failsafes logged")
        flagged, fails, warns = [], [], []
        for t, s, c in zip(err["t"], err["Subsys"], err["ECode"]):
            s, c = int(s), int(c)
            if s in OWNED_ELSEWHERE or c == 0:
                continue
            text, sev = describe_err(s, c)
            if s in FAIL_SUBSYSTEMS or sev == "fail":
                flagged += flag(event_windows([t]), "fail", text)
                fails.append((t, text))
            else:
                flagged += flag(event_windows([t]), "warn", text)
                warns.append((t, text))
        if fails:
            t, text = fails[0]
            finding = f"{text} at {fmt_t(t)}"
            if len(fails) > 1:
                finding += f", then {len(fails) - 1} more"
        elif warns:
            t, text = warns[0]
            finding = f"{text} at {fmt_t(t)}" + (f", plus {len(warns) - 1} more" if len(warns) > 1 else "")
        else:
            finding = "No failsafes; only cleared or informational errors logged"
        if lost:
            finding += f". {lost} more error{'s' if lost > 1 else ''} couldn't be identified (the codes are blank)"
        return self.result(finding, flagged, metrics={"failsafes": (len(fails), "count"),
                                                      "other_errors": (len(warns), "count")})
