"""Keeps damaged data out of the checks: impossible times, infinite readings, and events with no code.

A crash or power cut can leave garbage in a log. One garbled timestamp is enough to make a 3-minute flight
look years long, so each parser drops those rows before it works out the log's length.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from itertools import islice

import numpy as np
import pandas as pd

GAP_S = 600.0  # a stretch this far from everything else has to hold a fair number of rows to be believed
JUMP_S = 1.0  # a row this far from its neighbours, and out of order, is garbled


def _out_of_order(t: np.ndarray) -> np.ndarray:
    """Rows, in file order, whose time jumps away from the rows around them and back."""
    bad = np.zeros(t.size, bool)
    if t.size < 5:
        return bad
    back = np.diff(t) < 0
    if not back.any():
        return bad
    around = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(t, 2, mode="edge"), 5), axis=1)
    disordered = np.append(back, False) | np.insert(back, 0, False)
    return disordered & (np.abs(t - around) > JUMP_S)


def believable_times(times: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """{name: times in file order, seconds} -> {name: True where the time can be trusted}.

    Real gaps (disarmed between flights) are kept: each side of one has plenty of rows. Garbled times stand alone.
    """
    ok = {k: np.isfinite(t) for k, t in times.items()}
    for k, t in times.items():
        good = np.flatnonzero(ok[k])
        ok[k][good[_out_of_order(t[good])]] = False
    pool = np.sort(np.concatenate([t[ok[k]] for k, t in times.items()] or [np.array([])]))
    if pool.size == 0:
        return ok
    cuts = np.flatnonzero(np.diff(pool) > GAP_S)
    starts, ends = np.append(0, cuts + 1), np.append(cuts, pool.size - 1)
    sizes = ends - starts + 1
    enough = min(50.0, 0.01 * sizes.max())
    spans = [(pool[s], pool[e]) for s, e, n in zip(starts, ends, sizes) if n >= enough]
    for k, t in times.items():
        inside = np.zeros(t.size, bool)
        for lo, hi in spans:
            inside |= (t >= lo) & (t <= hi)
        ok[k] &= inside
    return ok


def damage_note(rows: int) -> str:
    return (f"Part of this log is damaged: {rows:,} {'entry' if rows == 1 else 'entries'} had an impossible time and "
            f"{'was' if rows == 1 else 'were'} left out. A crash or power cut while the log was being written can cause "
            "this. Other readings may be wrong too, so confirm anything surprising against another log.")


def readable_settings(pairs: Iterable[tuple[str, object]]) -> tuple[dict[str, float], list[str]]:
    """(settings, names of the ones whose value can't be read). A setting logged twice keeps its last readable value."""
    good, bad = {}, {}
    for name, value in pairs:
        try:
            v = float(value)
        except (TypeError, ValueError):
            v = np.nan
        if np.isfinite(v):
            good[str(name)] = v
        else:
            bad[str(name)] = True
    return good, [n for n in bad if n not in good]


def settings_note(names: list[str]) -> str:
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return (f"Setting{'s' if len(names) > 1 else ''} {shown} {'were' if len(names) > 1 else 'was'} unreadable and ignored. "
            "The log is probably damaged.")


def sections_note(names: list[str]) -> str:
    many = len(names) > 1
    return (f"Part of this log is damaged: the {', '.join(names)} section{'s' if many else ''} couldn't be read, so anything that "
            f"needs {'them' if many else 'it'} is missing from this report. If you still have the original, copy it from the drone again.")


def believable_start(rows: Iterable, work_out: Callable[[object], datetime]) -> datetime | None:
    """When the flight started, from the first few GPS rows that give a possible date. None if they don't."""
    for row in islice(rows, 5):
        try:
            when = work_out(row)
        except (ValueError, OverflowError, OSError):  # blank, infinite, or a year no calendar has
            continue
        if believable_date(when):
            return when.replace(microsecond=0)
    return None


def believable_date(when: datetime) -> bool:
    return when.year >= 2010 and when <= datetime.now(UTC) + timedelta(days=1)


CODES = {"ERR": ("Subsys", "ECode"), "EV": ("Id",), "MODE": ("ModeNum", "Mode"), "ARM": ("ArmState",)}
KEEP_INF = {"XKF4", "NKF4", "EKF4"}  # an infinite test ratio means the estimator disagrees completely: a real warning
INSTANCES = ("I", "Inst", "IMU", "C")


def clean_values(tables: dict[str, pd.DataFrame]) -> int:
    """Infinite readings become blank. Events, and sensor rows, that don't say which one they are get dropped.

    Returns how many error entries were dropped, so the failsafe check can say so instead of reporting none.
    """
    lost_errors = 0
    for name, df in list(tables.items()):
        nums = df.select_dtypes("number")
        if name not in KEEP_INF and np.isinf(nums.to_numpy(dtype=float)).any():
            df = df.assign(**{c: nums[c].replace([np.inf, -np.inf], np.nan) for c in nums.columns})
        need = [c for c in CODES.get(name, INSTANCES) if c in df.columns]
        if need and df[need].isna().to_numpy().any():
            kept = df.dropna(subset=need).reset_index(drop=True)
            lost_errors += len(df) - len(kept) if name == "ERR" else 0
            df = kept
        if name == "MODE" and "Rsn" in df.columns:
            df = df.assign(Rsn=df["Rsn"].fillna(0))
        tables[name] = df
    return lost_errors
