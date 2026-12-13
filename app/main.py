"""FastAPI app: startup sequence, security headers, routes.

    uvicorn app.main:app --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from app import api, cleanup, pages, repo
from app.config import Settings, get_settings
from app.db import get_engine
from app.jobs import JobRunner
from app.messages import message
from app.migrate import migrate

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"level": record.levelname, "logger": record.name, "event": record.getMessage()}
        for k in ("report_id", "reports_deleted", "files_deleted"):
            if hasattr(record, k):
                out[k] = getattr(record, k)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


def setup_logging(level: str) -> None:
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    root = logging.getLogger("defy")
    root.handlers[:] = [h]
    root.setLevel(level)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from engine.registry import validate
        from engine.thresholds import load_thresholds

        setup_logging(settings.log_level)
        engine = get_engine(settings.database_url)
        migrate(engine)  # 2
        with engine.begin() as c:  # 3
            repo.mark_interrupted(c, message("INTERRUPTED"), repo.now(), settings.result_ttl_days)
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        settings.upload_dir.chmod(0o700)
        cleanup.sweep_uploads(settings.upload_dir, engine, everything=True)  # 4
        validate(load_thresholds())  # 5
        runner = JobRunner(settings)
        app.state.settings, app.state.engine, app.state.runner = settings, engine, runner
        await runner.start()  # 6
        sweeper = asyncio.create_task(cleanup.loop(settings.upload_dir, engine))
        try:
            yield
        finally:
            sweeper.cancel()
            await runner.stop(grace_s=30)

    app = FastAPI(title="Defy flight log analyzer", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    app.include_router(api.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).with_name("static"))), name="static")
    return app


def __getattr__(name: str):  # `uvicorn app.main:app` builds the app lazily from the environment
    if name == "app":
        return create_app()
    raise AttributeError(name)
