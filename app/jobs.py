"""Job runner (in the web process) and run_job (in a fresh, memory-capped process per log)."""
from __future__ import annotations

import asyncio
import logging
import multiprocessing as mp
import os
import time
from dataclasses import dataclass
from pathlib import Path

from app import repo
from app.config import Settings
from app.db import get_engine
from app.messages import message

log = logging.getLogger("defy.jobs")


@dataclass(frozen=True)
class JobSpec:
    report_id: str
    path: str
    created_at: str
    file_size: int
    database_url: str
    ttl_days: int
    memory_mb: int


class ProgressWriter:
    """Writes progress only when it moves 5 points or a second has passed."""

    def __init__(self, engine, report_id: str):
        self.engine, self.report_id = engine, report_id
        self.last_p, self.last_t = -100, 0.0

    def __call__(self, p: int) -> None:
        t = time.monotonic()
        if p - self.last_p < 5 and t - self.last_t < 1.0 and p < 100:
            return
        self.last_p, self.last_t = p, t
        with self.engine.begin() as c:
            repo.set_progress(c, self.report_id, "analysing" if p >= 80 else "parsing", p)


def _fail(engine, spec: JobSpec, code: str, msg: str, started: float) -> None:
    at = repo.now()
    with engine.begin() as c:
        repo.set_failed(c, spec.report_id, code, msg, at, spec.ttl_days)
        repo.record_job_stats(c, created_at=spec.created_at, file_size=spec.file_size, status="failed",
                              error_code=code, seconds=round(time.monotonic() - started, 2))


def run_job(spec: JobSpec) -> None:
    """Runs in its own process (or inline in tests). Never raises; always deletes the raw log."""
    for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(var, "1")
    if spec.memory_mb and mp.current_process().name != "MainProcess":
        try:
            import resource
            limit = spec.memory_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        except (ImportError, ValueError, OSError):
            pass
    started = time.monotonic()
    engine = get_engine(spec.database_url)
    try:
        from engine import analyse
        from engine.context import NoFlight
        from engine.parse import ParseError

        try:
            with engine.begin() as c:
                repo.set_progress(c, spec.report_id, "parsing", 0)
            report = analyse(spec.path, on_progress=ProgressWriter(engine, spec.report_id),
                             report_id=spec.report_id)
            with engine.begin() as c:
                repo.save_result(c, spec.report_id, report, repo.now(), spec.ttl_days)
                repo.record_job_stats(c, created_at=spec.created_at, file_size=spec.file_size, status="done",
                                      error_code=None, seconds=round(time.monotonic() - started, 2),
                                      vehicle=report.summary.vehicle, firmware=report.summary.firmware,
                                      check_statuses={x.id: x.status.value for x in report.checks})
        except ParseError as e:
            _fail(engine, spec, e.code, message(e.code, vehicle=e.detail or "unsupported"), started)
        except NoFlight:
            _fail(engine, spec, "NO_FLIGHT", message("NO_FLIGHT"), started)
    except MemoryError:
        _fail(engine, spec, "OUT_OF_MEMORY", message("OUT_OF_MEMORY"), started)
    except Exception:  # noqa: BLE001 - the pilot gets INTERNAL; the traceback goes to the server log
        log.exception("job failed", extra={"report_id": spec.report_id})
        _fail(engine, spec, "INTERNAL", message("INTERNAL"), started)
    finally:
        Path(spec.path).unlink(missing_ok=True)  # the raw log never outlives its job


class JobRunner:
    def __init__(self, settings: Settings):
        self.s = settings
        self.queue: asyncio.Queue[JobSpec] = asyncio.Queue()
        self.tasks: list[asyncio.Task] = []
        self.running = 0
        self._ctx = mp.get_context("spawn")

    def can_accept(self) -> bool:
        return self.queue.qsize() < self.s.max_queued_jobs

    def spec(self, report_id: str, path: Path, created_at: str, file_size: int) -> JobSpec:
        return JobSpec(report_id, str(path), created_at, file_size, self.s.database_url,
                       self.s.result_ttl_days, self.s.job_memory_mb)

    async def submit(self, spec: JobSpec) -> None:
        await self.queue.put(spec)

    async def start(self) -> None:
        self.tasks = [asyncio.create_task(self._consume()) for _ in range(self.s.max_running_jobs)]

    async def stop(self, grace_s: float = 30) -> None:
        deadline = time.monotonic() + grace_s
        while self.running and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def _consume(self) -> None:
        while True:
            spec = await self.queue.get()
            self.running += 1
            try:
                await self._run(spec)
            except Exception:  # noqa: BLE001
                log.exception("runner error", extra={"report_id": spec.report_id})
            finally:
                self.running -= 1
                self.queue.task_done()

    async def _run(self, spec: JobSpec) -> None:
        if self.s.job_inline:
            await asyncio.to_thread(run_job, spec)
            return
        p = self._ctx.Process(target=run_job, args=(spec,), name=f"job-{spec.report_id[:8]}", daemon=True)
        p.start()
        await asyncio.to_thread(p.join, self.s.job_timeout_s)
        engine = get_engine(self.s.database_url)
        if p.is_alive():
            p.terminate()
            await asyncio.to_thread(p.join, 5)
            if p.is_alive():
                p.kill()
            with engine.begin() as c:
                repo.fail_if_running(c, spec.report_id, "TIMEOUT", message("TIMEOUT"), repo.now(), self.s.result_ttl_days)
        elif p.exitcode != 0:
            code = "OUT_OF_MEMORY" if p.exitcode in (-9, 137) else "INTERNAL"
            with engine.begin() as c:
                repo.fail_if_running(c, spec.report_id, code, message(code), repo.now(), self.s.result_ttl_days)
        Path(spec.path).unlink(missing_ok=True)  # second line of defence
