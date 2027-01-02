"""Shared check interface and helpers. A check's status is always derived from its flagged windows."""
from __future__ import annotations

import numpy as np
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

    def all_blank(self, what: str, causes: str, todo: str) -> CheckResult:
        """The log has the entries but nothing usable in them. Say what, why that happens and what to do about it."""
        return self.not_logged(f"The log has {what}, but the readings are blank, so there was nothing to judge. "
                               f"Likely causes: {causes}. {todo}")

    def unavailable(self, reason: str) -> CheckResult:
        """This kind of log never has the data, as opposed to this one log missing it."""
        return self.not_logged(reason).model_copy(update={"unavailable": True})


MIN_USABLE = 0.1  # with fewer than 1 reading in 10, a column says too little about the flight to judge
WORTH_SAYING = 0.1  # mention blanks left out once they are at least this share of the readings


def blank_share(values, span) -> float:
    """How much of a column is blank inside `span` (a mask); over the whole log if the span holds no rows."""
    v = np.asarray(values, dtype=float)
    v = v[np.asarray(span, bool)] if np.any(span) else v
    return float(np.mean(~np.isfinite(v))) if v.size else 1.0


def is_blank(values, span) -> bool:
    return blank_share(values, span) > 1 - MIN_USABLE


def join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}" if names else ""


def blanks_note(blank: list[str], shares: dict[str, float]) -> str:
    """What a finding adds when it was reached without all the readings. Empty if nothing is missing."""
    out = f". Not judged: {join(blank)} (readings are blank)" if blank else ""
    partly = {k: v for k, v in shares.items() if k not in blank and v >= WORTH_SAYING}
    if partly:
        out += f". Blank readings left out: {join([f'{100 * v:.0f}% of {k}' for k, v in partly.items()])}"
    return out


def shown(value: float, nd: int, limit: float | None = None) -> str:
    """A reading as text. It gets more decimals when rounding would put it on or past `limit`, and never rounds to 0."""
    if limit is not None:
        for n in range(nd, nd + 3):
            text = float(f"{value:.{n}f}")
            if (text > limit, text < limit) == (value > limit, value < limit):
                nd = n
                break
    if value > 0 and float(f"{value:.{nd}f}") == 0:
        return f"under {10 ** -nd:.{nd}f}"
    return f"{value:.{nd}f}"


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
    s = round(seconds)
    return f"{'-' if s < 0 else ''}{abs(s) // 60}:{abs(s) % 60:02d}"


def primary(df: pd.DataFrame | None, col: str) -> pd.DataFrame | None:
    if df is not None and col in df.columns:
        return df[df[col] == df[col].min()].reset_index(drop=True)
    return df


def longest(flagged_windows: list[Window]) -> Window | None:
    return max(flagged_windows, key=lambda w: w[1] - w[0]) if flagged_windows else None


def duration(ws: list[Window]) -> float:
    return W.total(ws)
