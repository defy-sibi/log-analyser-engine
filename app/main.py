"""FastAPI app: startup sequence, security headers, routes.

    uvicorn app.main:app --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import api, cleanup, observe, pages, payments, repo
from app.config import Settings, get_settings
from app.db import get_engine
from app.jobs import JobRunner
from app.messages import message
from app.migrate import migrate


def build_csp(tile_url: str = "") -> str:
    """Same-origin only, plus the map tile host when a basemap is configured (MapLibre fetches tiles and runs
    its renderer in a blob: worker)."""
    tiles = ""
    if tile_url:
        u = urlsplit(tile_url)
        tiles = f" {u.scheme}://{u.netloc}"
    return ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            f"img-src 'self' data: blob:{tiles}; connect-src 'self'{tiles}; worker-src 'self' blob:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


CSP = build_csp()


log = logging.getLogger("defy.web")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from engine.registry import validate
        from engine.thresholds import load_thresholds

        observe.setup(settings.obs_config())
        try:
            engine = get_engine(settings.database_url)
            migrate(engine)  # 2
            with engine.begin() as c:  # 3
                interrupted = repo.mark_interrupted(c, message("INTERRUPTED"), repo.now(), settings.result_ttl_days)
            if interrupted:
                log.error("server restarted while jobs were running", extra={"jobs_interrupted": interrupted})
            settings.upload_dir.mkdir(parents=True, exist_ok=True)
            settings.upload_dir.chmod(0o700)
            cleanup.sweep_uploads(settings.upload_dir, engine, everything=True)  # 4
            validate(load_thresholds())  # 5
            runner = JobRunner(settings)
            app.state.settings, app.state.engine, app.state.runner = settings, engine, runner
            app.state.provider = pay = payments.provider(settings)
            await runner.start()  # 6
        except Exception:
            log.critical("startup failed", exc_info=True)
            observe.flush_alerts()
            raise
        if settings.seller_problem:
            log.error("payments and policy pages are off: %s", settings.seller_problem)
        log.info("started", extra={"log_dir": str(settings.resolved_log_dir),
                                   "paywall": pay.name if pay else "off",
                                   "alerts": "email" if settings.obs_config().alert else "file only"})
        sweeper = asyncio.create_task(cleanup.loop(
            settings.upload_dir, engine, partial(payments.hourly, engine, settings, pay) if pay else None))
        try:
            yield
        finally:
            sweeper.cancel()
            await runner.stop(grace_s=30)

    app = FastAPI(title="Defy flight log analyzer", lifespan=lifespan, docs_url=None, redoc_url=None)
    csp = build_csp(settings.map_tile_url)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        try:
            with observe.context(method=request.method, path=request.url.path):
                resp = await call_next(request)
        except Exception:
            with observe.context(method=request.method, path=request.url.path):
                log.exception("request failed")
            resp = JSONResponse({"error": {"code": "INTERNAL", "message": message("INTERNAL")}}, status_code=500)
        resp.headers.setdefault("Content-Security-Policy", csp)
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
