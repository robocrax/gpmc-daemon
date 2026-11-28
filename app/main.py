"""FastAPI application factory."""
from __future__ import annotations

import os

# gpmc/client.py runs `signal.signal(SIGINT, ...)` at import time, which Python only
# permits on the main thread. FastAPI serves sync routes and we run upload cycles on
# worker threads, so the first `from gpmc import Client` there would raise
# "signal only works in main thread of the main interpreter". Import gpmc once here —
# module import happens on the main thread — so the signal registration succeeds and
# every later import is a cached no-op. uvicorn installs its own SIGINT handler after
# this import, so graceful shutdown is unaffected.
try:
    import gpmc  # noqa: F401
except Exception:
    pass

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import config, db, scheduler, security, shares, updater
from .routes import accounts, media, session, syncthing, update

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")


def create_app() -> FastAPI:
    db.init()

    # Bootstrap an initial UI password from the environment on first run.
    if config.INITIAL_UI_PASSWORD and not security.has_password():
        security.set_password(config.INITIAL_UI_PASSWORD)

    app = FastAPI(title=config.APP_NAME, version=config.VERSION, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def site_access(request, call_next):
        """Let googlephotos.robocrax.com find this companion and frame its dashboard; nobody else."""
        origin = request.headers.get("origin", "")
        allowed = config.COMPANION and origin in config.SITE_ORIGINS
        hello = request.url.path == "/api/companion/hello"
        if request.method == "OPTIONS" and hello:
            from fastapi.responses import Response
            resp = Response(status_code=204)
        else:
            resp = await call_next(request)
        if hello and allowed:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Methods"] = "GET"
            resp.headers["Access-Control-Allow-Private-Network"] = "true"
        if not request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-cache"   # the UI updates with the app
        frame = " ".join(config.SITE_ORIGINS) if config.COMPANION else ""
        resp.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {frame}".strip()
        return resp

    @app.get("/api/companion/hello")
    def companion_hello():
        """For the website: is a companion running here? Says nothing about accounts or photos."""
        if not config.COMPANION:
            from fastapi import HTTPException
            raise HTTPException(status_code=404)
        return {"app": "GPMC", "companion": True, "version": config.VERSION}
    app.include_router(session.router)
    app.include_router(accounts.router)
    app.include_router(media.router)
    app.include_router(syncthing.router)
    app.include_router(update.router)

    @app.on_event("startup")
    def _start() -> None:
        scheduler.start()
        shares.start()
        updater.start()

    # SPA + static assets (mounted last so /api/* wins).
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


app = create_app()
