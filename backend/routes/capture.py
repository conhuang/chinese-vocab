"""Multi-source capture routes (`POST /api/capture/text`, Phase 3)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.auth import AuthContext, rate_limit_dep, require_csrf
from backend.services.text_capture import capture_text_word

router = APIRouter(prefix="/api", tags=["capture"])

# SPEC §9.2: /api/capture/* rate-limited to 60 req/min per client IP
_capture_text_rate_limit = rate_limit_dep("capture_text", max_requests=60, window_seconds=60)


class CaptureTextRequest(BaseModel):
    word: str | None = Field(default=None, max_length=120)
    context: str | None = Field(default=None, max_length=4000)
    sourceType: str = Field(default="text", max_length=20)
    sourceTitle: str | None = Field(default=None, max_length=300)
    sourceAuthor: str | None = Field(default=None, max_length=200)
    sourceUrl: str | None = Field(default=None, max_length=2000)
    extractCandidates: bool = False
    waitForEnrichment: bool = False


@router.post("/capture/text")
async def post_capture_text(
    payload: CaptureTextRequest,
    _auth: AuthContext = Depends(require_csrf),
    _rl: None = Depends(_capture_text_rate_limit),
) -> JSONResponse:
    """Capture a Chinese word with optional sentence context, or extract sentence candidates."""
    status_code, body = await capture_text_word(
        word=payload.word,
        context=payload.context,
        source_type=payload.sourceType,
        source_title=payload.sourceTitle,
        source_author=payload.sourceAuthor,
        source_url=payload.sourceUrl,
        extract_candidates=payload.extractCandidates,
        wait_for_enrichment=payload.waitForEnrichment,
    )
    return JSONResponse(status_code=status_code, content=body)
