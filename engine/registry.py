"""The list of checks and run_all(), which isolates each check from the others."""
from __future__ import annotations

import logging

from engine.checks.attitude import AttitudeCheck
from engine.checks.base import Check
from engine.checks.battery import BatteryCheck
from engine.checks.ekf import EkfCheck
from engine.checks.failsafes import FailsafeCheck
from engine.checks.gps import GpsCheck
from engine.checks.motors import MotorCheck
from engine.checks.power import PowerCheck
from engine.checks.vibration import VibrationCheck
from engine.models import SEVERITY, CheckResult, FlightContext, Status
from engine.thresholds import ThresholdError, Thresholds

log = logging.getLogger("defy.engine")

CHECKS: list[Check] = [
    VibrationCheck(), GpsCheck(), EkfCheck(), PowerCheck(),
    FailsafeCheck(), AttitudeCheck(), MotorCheck(), BatteryCheck(),
]


def validate(cfg: Thresholds, checks: list[Check] = CHECKS) -> None:
    """Fail at startup, not on a user's log, when a check names a threshold that doesn't exist."""
    missing = [k for c in checks for k in c.threshold_keys if k not in cfg.keys()]
    if missing:
        raise ThresholdError(f"thresholds.yaml is missing: {', '.join(sorted(missing))}")


def why_missing(check: Check, missing: list[str], ctx: FlightContext) -> str:
    broken = [t for group in check.required for t in group if t in ctx.log.unreadable_tables and ctx.table(t) is None]
    if broken:
        return (f"The log has {' and '.join(broken)} entries, but that section is damaged and couldn't be read. This doesn't mean "
                "anything is wrong with the drone. If you still have the original log, copy it from the drone again.")
    return f"Not in this log: {', '.join(missing)}" + (
        ". Part of the log is damaged, so it may have been lost" if ctx.log.damaged else "")


def run_all(ctx: FlightContext, checks: list[Check] = CHECKS, report_id: str | None = None) -> list[CheckResult]:
    results: list[CheckResult] = []
    for check in checks:
        if check.id in ctx.log.unavailable:
            results.append(check.unavailable(ctx.log.unavailable[check.id]))
            continue
        missing = check.missing(ctx)
        if missing:
            results.append(check.not_logged(why_missing(check, missing, ctx)))
            continue
        try:
            results.append(check.run(ctx))
        except Exception:  # noqa: BLE001 - one broken check must not sink the report
            log.exception("check %s failed", check.id, extra={"report_id": report_id})
            results.append(CheckResult(id=check.id, title=check.title, status=Status.ERROR,
                                       finding="This check could not run on this log"))
    order = {c.id: i for i, c in enumerate(checks)}
    results.sort(key=lambda r: (r.unavailable, -SEVERITY[r.status], order.get(r.id, 99)))
    return results
