"""Shared check interface and helpers. A check's status is always derived from its flagged windows."""
from __future__ import annotations

import pandas as pd

from engine import windows as W
from engine.models import CheckResult, Flagged, FlightContext, Status, ThresholdUsed, Window


class Check:
    id: str = ""
    title: str = ""
    # Each inner tuple is "any of these tables". All groups must be satisfied, else not_logged.
    required: list[tuple[str, ...]] = []
    threshold_keys: list[str] = []
    signals: list[str] = []

    def missing(self, ctx: FlightContext) -> list[str]:
        labels = ctx.log.labels
        return ["/".join(dict.fromkeys(labels.get(t, t) for t in g))
                for g in self.required if not any(ctx.table(t) is not None for t in g)]

    def run(self, ctx: FlightContext) -> CheckResult:  # pragma: no cover - interface
        raise NotImplementedError

    def result(self, finding: str, flagged: list[Flagged] | None = None, *, metrics=None,
               used: dict[str, ThresholdUsed] | None = None, signals: list[str] | None = None,
               status: Status | None = None) -> CheckResult:
        flagged = sorted(flagged or [], key=lambda f: f.start_s)
        return CheckResult(
            id=self.id,
            title=self.title,
            status=status or status_of(flagged),
            finding=finding,
            metrics=metrics or {},
            windows=flagged,
            signals=signals if signals is not None else self.signals,
            thresholds_used=used or {},
        )

    def not_logged(self, finding: str) -> CheckResult:
        return CheckResult(id=self.id, title=self.title, status=Status.NOT_LOGGED, finding=finding,
                           signals=[])

    def unavailable(self, reason: str) -> CheckResult:
        """This kind of log never has the data, as opposed to this one log missing it."""
        return self.not_logged(reason).model_copy(update={"unavailable": True})


def flag(ws: list[Window], severity: str, note: str | None = None) -> list[Flagged]:
    return [Flagged(start_s=round(s, 2), end_s=round(e, 2), severity=severity, note=note) for s, e in ws]


def status_of(flagged: list[Flagged]) -> Status:
    if any(f.severity == "fail" for f in flagged):
        return Status.FAIL
    if any(f.severity == "warn" for f in flagged):
        return Status.WARN
    return Status.PASS


def err_rows(ctx: FlightContext, subsys: int, codes: set[int] | None = None) -> pd.DataFrame:
    err = ctx.table("ERR")
    if err is None or not {"Subsys", "ECode"} <= set(err.columns):
        return pd.DataFrame(columns=["t", "Subsys", "ECode"])
    rows = err[err["Subsys"] == subsys]
    if codes is not None:
        rows = rows[rows["ECode"].isin(list(codes))]
    return rows


def event_windows(times, before: float = 2.0, after: float = 2.0) -> list[Window]:
    return [(max(0.0, float(t) - before), float(t) + after) for t in times]


def fmt_t(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def primary(df: pd.DataFrame | None, col: str) -> pd.DataFrame | None:
    if df is not None and col in df.columns:
        return df[df[col] == df[col].min()].reset_index(drop=True)
    return df


def longest(flagged_windows: list[Window]) -> Window | None:
    return max(flagged_windows, key=lambda w: w[1] - w[0]) if flagged_windows else None


def duration(ws: list[Window]) -> float:
    return W.total(ws)
