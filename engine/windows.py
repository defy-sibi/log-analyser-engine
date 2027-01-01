"""Time-window maths shared by every check.

A window is (start_s, end_s). Every "for more than N seconds" rule goes through `where`, so a
single noisy sample on landing never triggers a warning.
"""
from __future__ import annotations

import numpy as np

from engine.models import Window


def where(t, cond, min_duration: float = 0.0, merge_gap: float = 1.0) -> list[Window]:
    """Runs of consecutive True samples, as time windows.

    A run starts at its first sample's time and ends at its last. Runs less than `merge_gap`
    seconds apart are joined, then runs shorter than `min_duration` are dropped.
    """
    t = np.asarray(t, dtype=float)
    cond = np.asarray(cond, dtype=bool)
    if t.size == 0 or not cond.any():
        return []
    padded = np.concatenate(([False], cond, [False])).astype(np.int8)
    edges = np.diff(padded)
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1) - 1
    runs = [(float(t[s]), float(t[e])) for s, e in zip(starts, ends)]
    merged: list[Window] = []
    for s, e in runs:
        if merged and s - merged[-1][1] < merge_gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return [(s, e) for s, e in merged if e - s >= min_duration]


def intersect(a: list[Window], b: list[Window]) -> list[Window]:
    out: list[Window] = []
    i = j = 0
    a, b = sorted(a), sorted(b)
    while i < len(a) and j < len(b):
        s = max(a[i][0], b[j][0])
        e = min(a[i][1], b[j][1])
        if s < e:
            out.append((s, e))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def union(ws: list[Window]) -> list[Window]:
    """Overlapping windows as one, so the same seconds are never counted twice."""
    out: list[Window] = []
    for s, e in sorted(ws):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def shrink(ws: list[Window], by: float) -> list[Window]:
    return [(s + by, e - by) for s, e in ws if (e - by) - (s + by) > 0]


def mask(t, ws: list[Window]) -> np.ndarray:
    """True where t falls inside any window (edges included)."""
    t = np.asarray(t, dtype=float)
    out = np.zeros(t.shape, dtype=bool)
    for s, e in ws:
        out |= (t >= s) & (t <= e)
    return out


def total(ws: list[Window]) -> float:
    return float(sum(e - s for s, e in ws))


def pad(ws: list[Window], before: float, after: float, limit: tuple[float, float] | None = None) -> list[Window]:
    out = []
    for s, e in ws:
        s2, e2 = s - before, e + after
        if limit:
            s2, e2 = max(limit[0], s2), min(limit[1], e2)
        out.append((s2, e2))
    return out
