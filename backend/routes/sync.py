"""Sync, enrichment, Kobo plugin push, and Study Digest EPUB routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Response
from pydantic import BaseModel, Field

from backend.auth import ApiError, AuthContext, rate_limit_dep, require_auth, require_csrf
from backend.db import get_read_conn
from backend.services.digest_epub import generate_study_digest_epub
from backend.services.dropbox_sync import (
    DropboxNotConfiguredError,
    SyncInProgressError,
    get_sync_status,
    sync_dropbox_kobo,
)
from backend.services.enrichment import GeminiNotConfiguredError, run_enrichment_once
from backend.services.kobo_plugin_sync import (
    MAX_KOBO_PLUGIN_WORDS,
    KoboPluginSyncValidationError,
    import_kobo_plugin_words,
)

router = APIRouter(prefix="/api", tags=["sync"])

_dropbox_rate_limit = rate_limit_dep("sync_dropbox", max_requests=10, window_seconds=3600)
_kobo_words_rate_limit = rate_limit_dep("sync_kobo_words", max_requests=30, window_seconds=3600)
_enrich_rate_limit = rate_limit_dep("enrich_run", max_requests=10, window_seconds=3600)


class SyncDropboxRequest(BaseModel):
    force: bool = False


class KoboWordPushItem(BaseModel):
    word: str
    book: str | None = None
    prevContext: str | None = None
    nextContext: str | None = None
    createTime: int | None = None
    reviewTime: int | None = None
    dueTime: int | None = None
    reviewCount: int | None = None
    streakCount: int | None = None


class SyncKoboWordsRequest(BaseModel):
    words: list[KoboWordPushItem] = Field(default_factory=list, max_length=MAX_KOBO_PLUGIN_WORDS)


class EnrichRunRequest(BaseModel):
    retryFailed: bool = False
    autoSplit: bool = False
    maxClusterSize: int = Field(default=35, ge=5, le=200)
    wordIds: list[str] | None = None
    ignoreDailyCap: bool = False


@router.post("/sync/dropbox")
async def post_sync_dropbox(
    payload: SyncDropboxRequest | None = Body(default=None),
    _auth: AuthContext = Depends(require_csrf),
    _rl: None = Depends(_dropbox_rate_limit),
) -> dict[str, Any]:
    """Trigger an on-demand Dropbox KOReader delta sync."""
    force = payload.force if payload is not None else False
    try:
        return await sync_dropbox_kobo(force=force)
    except DropboxNotConfiguredError as exc:
        raise ApiError(
            status_code=400,
            code="DROPBOX_NOT_CONFIGURED",
            message=str(exc),
        ) from exc
    except SyncInProgressError as exc:
        raise ApiError(
            status_code=409,
            code="SYNC_IN_PROGRESS",
            message=str(exc),
            details={"runId": exc.run_id},
        ) from exc


@router.post("/sync/kobo-words")
async def post_sync_kobo_words(
    payload: SyncKoboWordsRequest,
    _auth: AuthContext = Depends(require_csrf),
    _rl: None = Depends(_kobo_words_rate_limit),
) -> dict[str, Any]:
    """Accept direct KOReader vocabulary pushes from `moci.koplugin`."""
    try:
        items = [item.model_dump() for item in payload.words]
        return await import_kobo_plugin_words(items)
    except KoboPluginSyncValidationError as exc:
        raise ApiError(
            status_code=400,
            code="INVALID_PAYLOAD",
            message=str(exc),
        ) from exc


@router.get("/digest.epub")
async def get_study_digest_epub(
    scope: str = Query(default="due_and_next"),
    tier: int | None = Query(default=None, ge=1, le=4),
    clusterId: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    _auth: AuthContext = Depends(require_auth),
) -> Response:
    """Generate and download an e-ink-friendly EPUB 3 Study Digest."""
    async with get_read_conn() as conn:
        epub_bytes, filename = await generate_study_digest_epub(
            conn,
            scope=scope,
            tier=tier,
            cluster_id=clusterId,
            limit=limit,
        )
    return Response(
        content=epub_bytes,
        media_type="application/epub+zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/sync/status")
async def get_sync_status_route(
    _auth: AuthContext = Depends(require_auth),
) -> dict[str, Any]:
    """Return latest Dropbox sync status, enrichment queue counts, and worker flags."""
    return await get_sync_status()


@router.post("/enrich/run")
async def post_enrich_run(
    payload: EnrichRunRequest | None = Body(default=None),
    _auth: AuthContext = Depends(require_csrf),
    _rl: None = Depends(_enrich_rate_limit),
) -> dict[str, Any]:
    """Trigger immediate Gemini enrichment (and optional failed-word retry / cluster auto-split)."""
    req = payload if payload is not None else EnrichRunRequest()
    try:
        return await run_enrichment_once(
            retry_failed=req.retryFailed,
            auto_split=req.autoSplit,
            max_cluster_size=req.maxClusterSize,
            word_ids=req.wordIds,
            ignore_daily_cap=req.ignoreDailyCap,
        )
    except GeminiNotConfiguredError as exc:
        raise ApiError(
            status_code=400,
            code="GEMINI_NOT_CONFIGURED",
            message=str(exc),
        ) from exc
