"""Data model shared by the engine and the web service.

Internal objects that hold DataFrames are dataclasses. Everything that leaves the engine is a
pydantic model so it serialises to the stored JSON and the API without a second definition.
All times are seconds from log start.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Literal

import pandas as pd
from pydantic import BaseModel

if TYPE_CHECKING:  # pragma: no cover
    from engine.thresholds import Thresholds

Window = tuple[float, float]  # (start_s, end_s)


# --------------------------------------------------------------------------- internal


@dataclass(frozen=True)
class LogMeta:
    vehicle: str  # "ArduCopter"
    firmware: str  # "4.5.7"
    firmware_ok: bool  # Copter 4.x or newer
    board: str | None
    ekf_msg: str | None  # "XKF" (EKF3) | "NKF" (EKF2) | None
    start_utc: datetime | None
    duration_s: float
    autopilot: str = "ArduPilot"  # "ArduPilot" | "PX4" | "DJI"


@dataclass
class LogData:
    meta: LogMeta
    tables: dict[str, pd.DataFrame]
    params: dict[str, float]
    texts: list[tuple[float, str]] = field(default_factory=list)
    # Display names for "TABLE.Field" and "TABLE" when the tables were translated from another
    # format (PX4 topics are mapped onto the ArduPilot-shaped tables the checks read).
    labels: dict[str, str] = field(default_factory=dict)
    motor_map: dict[int, int] | None = None  # motor -> RCOU channel, when the format states it
    # check id -> why this kind of log can never support that check (DJI app logs)
    unavailable: dict[str, str] = field(default_factory=dict)
    unreadable_errors: int = 0  # error entries with a blank code: something was reported, but not what
    unreadable_tables: list[str] = field(default_factory=list)  # in the log, but too damaged to read
    unreadable_settings: list[str] = field(default_factory=list)  # left out of `params`
    damaged: bool = False  # part of the file couldn't be read, so data may be missing
    notes: list[str] = field(default_factory=list)  # about the file itself, shown at the top of the report


@dataclass
class FlightContext:
    log: LogData
    cfg: Thresholds
    armed: list[Window]
    flying: list[Window]
    steady: list[Window]
    motor_channels: dict[int, int]  # motor number -> RCOU channel number
    ended_armed: bool
    notes: list[str] = field(default_factory=list)

    def table(self, name: str) -> pd.DataFrame | None:
        df = self.log.tables.get(name)
        if df is None or df.empty:
            return None
        return df

    def param(self, name: str) -> float | None:
        return self.log.params.get(name)


# --------------------------------------------------------------------------- results


class Status(str, Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    NOT_LOGGED = "not_logged"
    ERROR = "error"


SEVERITY: dict[Status, int] = {
    Status.FAIL: 4,
    Status.ERROR: 3,
    Status.WARN: 2,
    Status.NOT_LOGGED: 1,
    Status.PASS: 0,
}


def overall_status(statuses) -> Status:
    """Worst of fail/error/warn if any; else pass if any check ran; not_logged only if none ran.

    A check that couldn't run doesn't hide the ones that passed; the page says how many didn't run.
    """
    statuses = [Status(s) for s in statuses]
    problems = [s for s in statuses if s in (Status.FAIL, Status.ERROR, Status.WARN)]
    if problems:
        return worst(problems)
    if statuses and all(s == Status.NOT_LOGGED for s in statuses):
        return Status.NOT_LOGGED
    return Status.PASS


def worst(statuses) -> Status:
    statuses = list(statuses)
    if not statuses:
        return Status.PASS
    return max(statuses, key=lambda s: SEVERITY[Status(s)])


class Flagged(BaseModel):
    start_s: float
    end_s: float
    severity: Literal["warn", "fail"]
    note: str | None = None


class ThresholdUsed(BaseModel):
    value: float | None
    unit: str
    source: Literal["ardupilot_docs", "px4_flight_review", "defy_starting_value", "log_param"]
    param: str | None = None


class CheckResult(BaseModel):
    id: str
    title: str
    status: Status
    finding: str
    metrics: dict[str, tuple[float, str]] = {}
    windows: list[Flagged] = []
    signals: list[str] = []
    thresholds_used: dict[str, ThresholdUsed] = {}
    unavailable: bool = False  # this kind of log never has the data; `finding` says why. Status is not_logged


class Event(BaseModel):
    t: float
    kind: Literal["mode", "error", "failsafe", "event", "message"]
    text: str
    severity: Literal["info", "warn", "fail"]


class FlightSummary(BaseModel):
    vehicle: str
    autopilot: str = "ArduPilot"
    firmware: str
    firmware_ok: bool
    start_utc: datetime | None
    duration_s: float
    armed_s: float
    max_alt_m: float | None
    distance_m: float | None
    max_speed_ms: float | None
    battery_used_mah: float | None  # None when no current sensor is reporting
    took_off: bool | None = None  # None when the log can't tell (no altitude or land detector)


class Report(BaseModel):
    engine_version: str
    thresholds_version: str
    overall: Status
    summary: FlightSummary
    checks: list[CheckResult]
    events: list[Event]
    notes: list[str] = []
    signals: dict[str, dict[str, list]] = {}

    def body(self) -> dict:
        """The report as stored and served, without the plot series."""
        return self.model_dump(mode="json", exclude={"signals"})
