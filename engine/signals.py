"""Plot series per check, downsampled so a report page stays light.

Min-max downsampling keeps each bucket's lowest and highest point in time order, so a spike is
never hidden the way plain decimation would hide it.
"""
from __future__ import annotations

import numpy as np

from engine.models import CheckResult, FlightContext

MAX_POINTS = 2000


def minmax_downsample(t, y, max_points: int = MAX_POINTS) -> tuple[np.ndarray, np.ndarray]:
    t = np.asarray(t, float)
    y = np.asarray(y, float)
    n = t.size
    if n <= max_points:
        return t, y
    buckets = max(1, max_points // 2)
    edges = np.linspace(0, n, buckets + 1, dtype=int)
    idx: list[int] = []
    for a, b in zip(edges[:-1], edges[1:]):
        if b <= a:
            continue
        seg = y[a:b]
        if np.all(np.isnan(seg)):
            idx.append(a)
            continue
        lo, hi = a + int(np.nanargmin(seg)), a + int(np.nanargmax(seg))
        idx.extend(sorted({lo, hi}))
    sel = np.array(idx, dtype=int)
    return t[sel], y[sel]


def _round(a: np.ndarray, nd: int) -> list:
    return [None if np.isnan(v) else round(float(v), nd) for v in a]


def series_for(result: CheckResult, ctx: FlightContext, max_points: int = MAX_POINTS) -> dict:
    """{"lines": [{"name", "t": [...], "y": [...]}], "windows": [[s, e, sev], ...]}"""
    lines = []
    for sig in result.signals:
        table, _, field = sig.partition(".")
        df = ctx.table(table)
        if df is None or field not in df.columns:
            continue
        for inst_col in ("I", "Inst", "IMU", "C"):
            if inst_col in df.columns:
                df = df[df[inst_col] == df[inst_col].min()]
                break
        t, y = minmax_downsample(df["t"].to_numpy(), df[field].to_numpy(dtype=float), max_points)
        lines.append({"name": ctx.log.labels.get(sig, sig), "t": _round(t, 2), "y": _round(y, 3)})
    return {
        "lines": lines,
        "windows": [[w.start_s, w.end_s, w.severity] for w in result.windows],
    }
