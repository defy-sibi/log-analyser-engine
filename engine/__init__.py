"""Defy check engine: ArduPilot Copter (.bin) or PX4 multicopter (.ulg) log -> health report.

    from engine import analyse
    report = analyse("flight.bin")
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

ENGINE_VERSION = "0.2.0"


def _scaled(cb: Callable[[int], None] | None, lo: int, hi: int):
    if cb is None:
        return None
    return lambda p: cb(lo + int((hi - lo) * p / 100))


def analyse(path, on_progress: Callable[[int], None] | None = None, report_id: str | None = None):
    from engine.context import build_context
    from engine.events import build_events
    from engine.models import Report, overall_status
    from engine.parse import parse_log
    from engine.registry import run_all, validate
    from engine.signals import series_for
    from engine.summary import flight_summary
    from engine.thresholds import load_thresholds

    cfg = load_thresholds()
    validate(cfg)
    log = parse_log(Path(path), on_progress=_scaled(on_progress, 0, 80))
    ctx = build_context(log, cfg)
    if on_progress:
        on_progress(85)
    checks = run_all(ctx, report_id=report_id)
    if on_progress:
        on_progress(95)
    summary = flight_summary(ctx)
    notes = list(ctx.notes)
    if summary.took_off is False:
        s = round(summary.armed_s)
        notes.insert(0, f"Armed for {s // 60}:{s % 60:02d} but never took off: this looks like a ground test, "
                        "so checks that need flight had little or nothing to judge.")
    report = Report(
        engine_version=ENGINE_VERSION,
        thresholds_version=cfg.version,
        overall=overall_status(c.status for c in checks),
        summary=summary,
        checks=checks,
        events=build_events(log),
        notes=notes,
        signals={c.id: series_for(c, ctx) for c in checks if c.signals},
    )
    if on_progress:
        on_progress(100)
    return report
