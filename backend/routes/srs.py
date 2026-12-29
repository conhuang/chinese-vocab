"""Shared FSRS spaced-repetition endpoints (SPEC §5.2)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from backend.auth import ApiError, AuthContext, require_auth, require_csrf
from backend.db import get_read_conn, now_ms, write_transaction
from backend.srs import VALID_RATINGS, compute_next_review, row_to_srs_card

router = APIRouter(prefix="/api/srs", tags=["srs"])

UNDO_WINDOW_MS = 15 * 60 * 1000
VALID_SURFACES = frozenset({"ios", "desktop", "kobo", "unknown"})
VALID_DB_STATUSES = frozenset({"learning", "review", "mastered"})


class ReviewRequest(BaseModel):
    clientReviewId: str | None = Field(default=None, max_length=128)
    wordId: str = Field(min_length=1, max_length=128)
    rating: Literal["again", "hard", "good", "easy"]
    clientReviewedAt: int | None = None
    surface: str = "unknown"


class UndoRequest(BaseModel):
    reviewLogId: int | None = None


class SrsCardInput(BaseModel):
    id: str | None = None
    status: str
    reps: int = 0
    lapses: int = 0
    stability: float = 0.0
    difficulty: float = 5.0
    intervalDays: float = 0.0
    dueAt: int
    lastReviewedAt: int


class PutSrsRequest(BaseModel):
    cards: dict[str, SrsCardInput] = Field(default_factory=dict)
    mode: Literal["merge", "replace"] = "merge"


def _start_of_today_ms(tz_offset_minutes: int = 0) -> int:
    """Return epoch ms for local midnight given client timezone offset minutes (JS getTimezoneOffset)."""
    now = now_ms()
    offset_ms = tz_offset_minutes * 60 * 1000
    # Shift into client-local frame, floor to midnight, shift back to UTC
    local_ms = now - offset_ms
    local_dt = datetime.fromtimestamp(local_ms / 1000.0, tz=timezone.utc)
    midnight_local = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight_local.timestamp() * 1000) + offset_ms


@router.get("")
async def get_srs(
    tzOffsetMinutes: int = Query(default=0, ge=-840, le=840),
    _auth: AuthContext = Depends(require_auth),
) -> dict[str, Any]:
    """Return all `srs_state` cards plus `serverTime`, `reviewedToday`, `newStudiedToday`."""
    server_time = now_ms()
    today_start = _start_of_today_ms(tzOffsetMinutes)

    async with get_read_conn() as conn:
        cur = await conn.execute("SELECT * FROM srs_state")
        rows = await cur.fetchall()
        cards = {row["word_id"]: row_to_srs_card(row) for row in rows}

        stats_cur = await conn.execute(
            "SELECT "
            "  COUNT(*) AS reviewed_today, "
            "  SUM(CASE WHEN prev_state_json IS NULL THEN 1 ELSE 0 END) AS new_studied_today "
            "FROM review_logs "
            "WHERE undone_at IS NULL AND reviewed_at >= ?",
            (today_start,),
        )
        stats_row = await stats_cur.fetchone()

    return {
        "cards": cards,
        "serverTime": server_time,
        "reviewedToday": int(stats_row["reviewed_today"] or 0) if stats_row else 0,
        "newStudiedToday": int(stats_row["new_studied_today"] or 0) if stats_row else 0,
    }


@router.post("/review")
async def record_review(
    body: ReviewRequest,
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Record a single FSRS review atomically with `clientReviewId` retry idempotency."""
    if body.rating not in VALID_RATINGS:
        raise ApiError(422, "VALIDATION_ERROR", f"Invalid rating: {body.rating}")

    surface = body.surface if body.surface in VALID_SURFACES else "unknown"
    client_review_id = body.clientReviewId.strip() if body.clientReviewId else None
    server_now = now_ms()

    # Honor clientReviewedAt for offline replay if plausible (positive and <= now + 5m)
    if (
        body.clientReviewedAt is not None
        and body.clientReviewedAt > 0
        and body.clientReviewedAt <= server_now + 5 * 60 * 1000
    ):
        reviewed_at = int(body.clientReviewedAt)
    else:
        reviewed_at = server_now

    async with write_transaction() as conn:
        # 1. Idempotency check on clientReviewId
        if client_review_id:
            dup_cur = await conn.execute(
                "SELECT id, word_id FROM review_logs WHERE client_review_id = ?",
                (client_review_id,),
            )
            dup_row = await dup_cur.fetchone()
            if dup_row is not None:
                srs_cur = await conn.execute(
                    "SELECT * FROM srs_state WHERE word_id = ?",
                    (dup_row["word_id"],),
                )
                srs_row = await srs_cur.fetchone()
                card = row_to_srs_card(srs_row) if srs_row is not None else None
                return {
                    "card": card,
                    "reviewLogId": int(dup_row["id"]),
                    "idempotent": True,
                }

        # 2. Verify word exists
        w_cur = await conn.execute("SELECT id FROM words WHERE id = ?", (body.wordId,))
        if await w_cur.fetchone() is None:
            raise ApiError(404, "NOT_FOUND", f"Word '{body.wordId}' not found.")

        # 3. Snapshot previous SRS state
        prev_cur = await conn.execute("SELECT * FROM srs_state WHERE word_id = ?", (body.wordId,))
        prev_row = await prev_cur.fetchone()
        prev_state = row_to_srs_card(prev_row) if prev_row is not None else None
        prev_state_json = json.dumps(prev_state, ensure_ascii=False) if prev_state is not None else None

        # 4. Compute canonical FSRS next state
        next_card = compute_next_review(body.wordId, prev_state, body.rating, reviewed_at)

        # 5. Upsert srs_state
        await conn.execute(
            "INSERT INTO srs_state "
            "  (word_id, status, reps, lapses, stability, difficulty, interval_days, "
            "   due_at, last_reviewed_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(word_id) DO UPDATE SET "
            "  status = excluded.status, "
            "  reps = excluded.reps, "
            "  lapses = excluded.lapses, "
            "  stability = excluded.stability, "
            "  difficulty = excluded.difficulty, "
            "  interval_days = excluded.interval_days, "
            "  due_at = excluded.due_at, "
            "  last_reviewed_at = excluded.last_reviewed_at, "
            "  updated_at = excluded.updated_at",
            (
                next_card["id"],
                next_card["status"],
                next_card["reps"],
                next_card["lapses"],
                next_card["stability"],
                next_card["difficulty"],
                next_card["intervalDays"],
                next_card["dueAt"],
                next_card["lastReviewedAt"],
                server_now,
            ),
        )

        # 6. Append review_logs
        log_cur = await conn.execute(
            "INSERT INTO review_logs "
            "  (client_review_id, word_id, rating, reviewed_at, prev_state_json, "
            "   new_stability, new_due_at, client_surface) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                client_review_id,
                body.wordId,
                body.rating,
                reviewed_at,
                prev_state_json,
                next_card["stability"],
                next_card["dueAt"],
                surface,
            ),
        )
        review_log_id = int(log_cur.lastrowid)

    return {
        "card": next_card,
        "reviewLogId": review_log_id,
    }


@router.post("/undo")
async def undo_review(
    body: UndoRequest | None = Body(default=None),
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Reverse the most recent (or specified) non-undone review within a 15-minute window."""
    now = now_ms()
    target_id = body.reviewLogId if body is not None else None

    async with write_transaction() as conn:
        if target_id is not None:
            cur = await conn.execute(
                "SELECT * FROM review_logs WHERE id = ? AND undone_at IS NULL",
                (target_id,),
            )
        else:
            cur = await conn.execute(
                "SELECT * FROM review_logs WHERE undone_at IS NULL "
                "ORDER BY reviewed_at DESC, id DESC LIMIT 1"
            )
        log = await cur.fetchone()
        if log is None:
            raise ApiError(404, "NOT_FOUND", "No recent review available to undo.")

        if now - int(log["reviewed_at"]) > UNDO_WINDOW_MS:
            raise ApiError(
                400,
                "UNDO_EXPIRED",
                "Undo is only available within 15 minutes of a review.",
            )

        word_id = str(log["word_id"])
        prev_json = log["prev_state_json"]
        if prev_json is None:
            await conn.execute("DELETE FROM srs_state WHERE word_id = ?", (word_id,))
            restored_card = None
        else:
            restored_card = json.loads(prev_json)
            await conn.execute(
                "INSERT INTO srs_state "
                "  (word_id, status, reps, lapses, stability, difficulty, interval_days, "
                "   due_at, last_reviewed_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(word_id) DO UPDATE SET "
                "  status = excluded.status, "
                "  reps = excluded.reps, "
                "  lapses = excluded.lapses, "
                "  stability = excluded.stability, "
                "  difficulty = excluded.difficulty, "
                "  interval_days = excluded.interval_days, "
                "  due_at = excluded.due_at, "
                "  last_reviewed_at = excluded.last_reviewed_at, "
                "  updated_at = excluded.updated_at",
                (
                    word_id,
                    restored_card["status"],
                    int(restored_card["reps"]),
                    int(restored_card["lapses"]),
                    float(restored_card["stability"]),
                    float(restored_card["difficulty"]),
                    float(restored_card["intervalDays"]),
                    int(restored_card["dueAt"]),
                    int(restored_card["lastReviewedAt"]),
                    now,
                ),
            )

        await conn.execute(
            "UPDATE review_logs SET undone_at = ? WHERE id = ?",
            (now, int(log["id"])),
        )

    return {
        "undone": True,
        "reviewLogId": int(log["id"]),
        "wordId": word_id,
        "card": restored_card,
    }


@router.put("")
async def put_srs(
    body: PutSrsRequest,
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Bulk merge or replace SRS state (used by Phase 1 localStorage migration & JSON import)."""
    now = now_ms()
    imported = 0
    skipped_ids: list[str] = []

    async with write_transaction() as conn:
        w_cur = await conn.execute("SELECT id FROM words")
        valid_word_ids = {str(r["id"]) for r in await w_cur.fetchall()}

        if body.mode == "replace":
            await conn.execute("DELETE FROM srs_state")
            existing_map: dict[str, dict[str, Any]] = {}
        else:
            e_cur = await conn.execute("SELECT word_id, last_reviewed_at, reps FROM srs_state")
            existing_map = {
                str(r["word_id"]): {
                    "last_reviewed_at": int(r["last_reviewed_at"]),
                    "reps": int(r["reps"]),
                }
                for r in await e_cur.fetchall()
            }

        for word_id, card in body.cards.items():
            if word_id not in valid_word_ids:
                skipped_ids.append(word_id)
                continue
            if card.status not in VALID_DB_STATUSES:
                # 'new' cards have no srs_state row
                continue

            if body.mode == "merge" and word_id in existing_map:
                cur_info = existing_map[word_id]
                if card.lastReviewedAt < cur_info["last_reviewed_at"] or (
                    card.lastReviewedAt == cur_info["last_reviewed_at"]
                    and card.reps <= cur_info["reps"]
                ):
                    continue

            await conn.execute(
                "INSERT INTO srs_state "
                "  (word_id, status, reps, lapses, stability, difficulty, interval_days, "
                "   due_at, last_reviewed_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(word_id) DO UPDATE SET "
                "  status = excluded.status, "
                "  reps = excluded.reps, "
                "  lapses = excluded.lapses, "
                "  stability = excluded.stability, "
                "  difficulty = excluded.difficulty, "
                "  interval_days = excluded.interval_days, "
                "  due_at = excluded.due_at, "
                "  last_reviewed_at = excluded.last_reviewed_at, "
                "  updated_at = excluded.updated_at",
                (
                    word_id,
                    card.status,
                    int(card.reps),
                    int(card.lapses),
                    float(card.stability),
                    float(card.difficulty),
                    float(card.intervalDays),
                    int(card.dueAt),
                    int(card.lastReviewedAt),
                    now,
                ),
            )
            imported += 1

    return {
        "imported": imported,
        "skippedIds": skipped_ids,
        "mode": body.mode,
    }


@router.delete("/{word_id}")
async def reset_card(
    word_id: str,
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Reset a single card back to `new` (deletes `srs_state` row; preserves `review_logs`)."""
    async with write_transaction() as conn:
        cur = await conn.execute("DELETE FROM srs_state WHERE word_id = ?", (word_id,))
        deleted = (cur.rowcount or 0) > 0

    return {
        "reset": True,
        "wordId": word_id,
        "existed": deleted,
    }
