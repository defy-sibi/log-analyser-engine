"""Defy check engine: ArduPilot Copter (.bin), PX4 multicopter (.ulg) or DJI app (.txt) log -> health report.

    from engine import analyse
    report = analyse("flight.bin")
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("defy.engine")

ENGINE_VERSION = "0.6.3"


def _scaled(cb: Callable[[int], None] | None, lo: int, hi: int):
    if cb is None:
        return None
    return lambda p: cb(lo + int((hi - lo) * p / 100))


def analyse(path, on_progress: Callable[[int], None] | None = None, report_id: str | None = None,
            dji_api_key: str | None = None):
    from engine.clean import clean_values
    from engine.context import build_context
    from engine.events import build_events
    from engine.models import Report, overall_status
    from engine.parse import parse_log
    from engine.registry import run_all, validate
    from engine.signals import series_for
    from engine.summary import flight_summary
    from engine.thresholds import load_thresholds
    from engine.track import flight_track

    cfg = load_thresholds()
    validate(cfg)
    data = parse_log(Path(path), on_progress=_scaled(on_progress, 0, 80), dji_api_key=dji_api_key)
    m = data.meta
    log.info("parsed", extra={"autopilot": m.autopilot, "vehicle": m.vehicle, "firmware": m.firmware,
                              "board": m.board, "duration_s": round(m.duration_s, 1),
                              "tables": ",".join(sorted(data.tables))})
    data.unreadable_errors = clean_values(data.tables)
    ctx = build_context(data, cfg)
    log.info("flight context", extra={"armed_s": round(sum(e - s for s, e in ctx.armed), 1),
                                      "flying_s": round(sum(e - s for s, e in ctx.flying), 1)})
    if on_progress:
        on_progress(85)
    checks = run_all(ctx, report_id=report_id)
    if on_progress:
        on_progress(95)
    summary = flight_summary(ctx)
    notes = [*data.notes, *ctx.notes]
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
        events=build_events(data),
        notes=notes,
        signals={c.id: series_for(c, ctx) for c in checks if c.signals},
    )
    track = flight_track(ctx)
    if track:
        report.signals["map"] = {"track": track}
    if on_progress:
        on_progress(100)
    return report
