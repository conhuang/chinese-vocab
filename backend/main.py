"""MoCi FastAPI application entrypoint (`uvicorn backend.main:app --workers 1`)."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.auth import ApiError
from backend.config import get_settings
from backend.db import get_read_conn, init_db
from backend.routes import auth as auth_routes
from backend.routes import capture as capture_routes
from backend.routes import dataset as dataset_routes
from backend.routes import srs as srs_routes
from backend.routes import words as words_routes
from backend.scoring import get_cedict_entry_count, load_cedict

logger = logging.getLogger("moci.main")


def _try_import(module_path: str) -> Any | None:
    try:
        return importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        # Only swallow when the optional module itself isn't present yet
        if exc.name == module_path or module_path.startswith(f"{exc.name}."):
            return None
        raise


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite + crash recovery, pre-load CC-CEDICT, and manage background workers."""
    recovered = await init_db()
    if any(recovered.values()):
        logger.info("Startup crash recovery completed: %s", recovered)

    await asyncio.to_thread(load_cedict)

    enrichment_mod = _try_import("backend.services.enrichment")
    scheduler_mod = _try_import("backend.services.scheduler")

    if enrichment_mod and hasattr(enrichment_mod, "start_enrichment_worker"):
        await _maybe_await(enrichment_mod.start_enrichment_worker())
    if scheduler_mod and hasattr(scheduler_mod, "start_scheduler"):
        await _maybe_await(scheduler_mod.start_scheduler())

    try:
        yield
    finally:
        if scheduler_mod and hasattr(scheduler_mod, "stop_scheduler"):
            try:
                await _maybe_await(scheduler_mod.stop_scheduler())
            except Exception:
                logger.exception("Error stopping scheduler")
        if enrichment_mod and hasattr(enrichment_mod, "stop_enrichment_worker"):
            try:
                await _maybe_await(enrichment_mod.stop_enrichment_worker())
            except Exception:
                logger.exception("Error stopping enrichment worker")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="墨词 MoCi API", version="2.0.0", lifespan=lifespan)

    # CORS: strictly same-origin in production; allow Vite dev server only in development
    if not settings.is_production:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            ],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["ETag"],
        )

    # Consistent SPEC §5 error envelope handlers
    @app.exception_handler(ApiError)
    async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.detail)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed.",
                    "details": {"errors": exc.errors()},
                }
            },
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "error" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": str(exc.detail),
                }
            },
        )

    # Health endpoint (unauthenticated readiness check, SPEC §5.1)
    @app.get("/api/health", tags=["health"])
    async def health() -> dict[str, Any]:
        db_status = "ok"
        total_words = 0
        pending_enrichments = 0
        failed_enrichments = 0
        last_dropbox_sync: dict[str, Any] | None = None

        try:
            async with get_read_conn() as conn:
                w_cur = await conn.execute(
                    "SELECT "
                    "  COUNT(*) AS total, "
                    "  SUM(CASE WHEN enrichment_status IN ('pending', 'enriching') THEN 1 ELSE 0 END) AS pending, "
                    "  SUM(CASE WHEN enrichment_status = 'failed' THEN 1 ELSE 0 END) AS failed "
                    "FROM words WHERE archived = 0"
                )
                w_row = await w_cur.fetchone()
                if w_row is not None:
                    total_words = int(w_row["total"] or 0)
                    pending_enrichments = int(w_row["pending"] or 0)
                    failed_enrichments = int(w_row["failed"] or 0)

                s_cur = await conn.execute(
                    "SELECT status, finished_at, words_added "
                    "FROM sync_runs WHERE source = 'dropbox_kobo' "
                    "ORDER BY started_at DESC, id DESC LIMIT 1"
                )
                s_row = await s_cur.fetchone()
                if s_row is not None:
                    last_dropbox_sync = {
                        "status": s_row["status"],
                        "finishedAt": s_row["finished_at"],
                        "wordsAdded": int(s_row["words_added"] or 0),
                    }
        except Exception:
            db_status = "error"

        return {
            "status": "ok" if db_status == "ok" else "degraded",
            "db": db_status,
            "cedictEntries": get_cedict_entry_count(),
            "totalWords": total_words,
            "pendingEnrichments": pending_enrichments,
            "failedEnrichments": failed_enrichments,
            "lastDropboxSync": last_dropbox_sync,
        }

    # Core Phase 2 & Phase 3 routers
    app.include_router(dataset_routes.router)
    app.include_router(srs_routes.router)
    app.include_router(auth_routes.router)
    app.include_router(words_routes.router)
    app.include_router(capture_routes.router)

    # Optional sync/enrichment router (owned by backend-sync)
    sync_routes = _try_import("backend.routes.sync")
    if sync_routes and hasattr(sync_routes, "router"):
        app.include_router(sync_routes.router)

    # Serve built React/Vite frontend from web/dist if available
    web_dist = settings.web_dist_dir
    if web_dist.exists() and (web_dist / "index.html").exists():
        assets_dir = web_dist / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        web_dist_resolved = web_dist.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> Any:
            if full_path == "api" or full_path.startswith("api/"):
                raise ApiError(404, "NOT_FOUND", "API endpoint not found.")

            if full_path:
                candidate = (web_dist_resolved / full_path).resolve()
                try:
                    candidate.relative_to(web_dist_resolved)
                except ValueError as exc:
                    raise ApiError(404, "NOT_FOUND", "Not found.") from exc
                if candidate.is_file():
                    headers = {}
                    if candidate.name == "sw.js":
                        headers["Cache-Control"] = "no-cache"
                    return FileResponse(str(candidate), headers=headers)

            return FileResponse(
                str(web_dist_resolved / "index.html"),
                headers={"Cache-Control": "no-cache"},
            )

    return app


app = create_app()
