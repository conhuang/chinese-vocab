"""Dataset & full-deck export routes (`GET /api/dataset`, `GET /api/export`)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from backend.auth import AuthContext, require_auth
from backend.db import get_dataset_version, get_read_conn
from backend.scoring import build_dataset_payload
from backend.srs import row_to_srs_card

router = APIRouter(prefix="/api", tags=["dataset"])


def _etag_matches(if_none_match: str | None, current_etag: str) -> bool:
    if not if_none_match:
        return False
    raw = if_none_match.strip()
    if raw == "*":
        return True
    for candidate in raw.split(","):
        tok = candidate.strip()
        if tok.startswith("W/"):
            tok = tok[2:].strip()
        if tok == current_etag:
            return True
    return False


@router.get("/dataset")
async def get_dataset(
    request: Request,
    _auth: AuthContext = Depends(require_auth),
) -> Response:
    """Return the compiled `VocabDataset` with monotonic `dataset_version` ETag caching."""
    async with get_read_conn() as conn:
        version = await get_dataset_version(conn)
        etag = f'"v{version}"'
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(
                status_code=304,
                headers={"ETag": etag, "Cache-Control": "no-cache"},
            )
        payload = await build_dataset_payload(conn)

    return JSONResponse(
        content=payload,
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )


@router.get("/export")
async def export_all(
    _auth: AuthContext = Depends(require_auth),
) -> Response:
    """Download complete JSON snapshot of words, contexts, clusters, and SRS state."""
    async with get_read_conn() as conn:
        dataset = await build_dataset_payload(conn)
        srs_cur = await conn.execute("SELECT * FROM srs_state ORDER BY word_id ASC")
        srs_rows = await srs_cur.fetchall()
        srs_store = {row["word_id"]: row_to_srs_card(row) for row in srs_rows}

        log_cur = await conn.execute("SELECT COUNT(*) AS cnt FROM review_logs WHERE undone_at IS NULL")
        log_row = await log_cur.fetchone()
        review_count = int(log_row["cnt"]) if log_row else 0

    now = datetime.now(timezone.utc)
    snapshot = {
        "exportedAt": now.isoformat(),
        "datasetVersion": dataset["datasetVersion"],
        "dataset": dataset,
        "srs": srs_store,
        "reviewLogsCount": review_count,
    }
    filename = f"moci-export-{now.date().isoformat()}.json"
    body = json.dumps(snapshot, ensure_ascii=False, indent=2)
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
