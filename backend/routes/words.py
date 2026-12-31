"""Word & context management endpoints (`PATCH/DELETE /api/words/{id}`, `/api/contexts/{id}`)."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.auth import ApiError, AuthContext, require_csrf
from backend.db import increment_dataset_version, now_ms, write_transaction
from backend.scoring import (
    _select_primary_context,
    get_pinyin_data,
    lookup_dictionary,
    normalize_text,
    recompute_all_rankings,
)
from backend.services.text_capture import split_context_around_word, validate_source_url

router = APIRouter(prefix="/api", tags=["words"])


class PatchWordRequest(BaseModel):
    primaryContextId: int | None = None
    pinyinOverride: str | None = Field(default=None, max_length=128)
    usageNote: str | None = Field(default=None, max_length=600)
    archived: bool | None = None


class PatchContextRequest(BaseModel):
    sourceTitle: str | None = Field(default=None, max_length=300)
    sourceAuthor: str | None = Field(default=None, max_length=200)
    sourceUrl: str | None = Field(default=None, max_length=2000)
    prev: str | None = Field(default=None, max_length=500)
    next: str | None = Field(default=None, max_length=500)
    full: str | None = Field(default=None, max_length=1000)
    fullContext: str | None = Field(default=None, max_length=1000)
    contextMeaning: str | None = Field(default=None, max_length=600)
    pinyinOverride: str | None = Field(default=None, max_length=128)
    videoTimestampSec: int | None = Field(default=None, ge=0)


def _validate_http_url(url: str | None) -> str | None:
    return validate_source_url(url)


@router.patch("/words/{word_id}")
async def patch_word(
    word_id: str,
    body: PatchWordRequest,
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Edit word-level overrides (`primaryContextId`, `pinyinOverride`, `usageNote`, `archived`)."""
    provided = body.model_fields_set
    if not provided:
        raise ApiError(400, "VALIDATION_ERROR", "No fields provided to update.")

    now = now_ms()
    async with write_transaction() as conn:
        w_cur = await conn.execute("SELECT * FROM words WHERE id = ?", (word_id,))
        word_row = await w_cur.fetchone()
        if word_row is None:
            raise ApiError(404, "NOT_FOUND", f"Word '{word_id}' not found.")

        updates: dict[str, Any] = {"updated_at": now}
        needs_recompute = False

        if "primaryContextId" in provided:
            if body.primaryContextId is None:
                updates["primary_context_id"] = None
            else:
                c_cur = await conn.execute(
                    "SELECT id FROM word_contexts WHERE id = ? AND word_id = ?",
                    (body.primaryContextId, word_id),
                )
                if await c_cur.fetchone() is None:
                    raise ApiError(
                        400,
                        "VALIDATION_ERROR",
                        "primaryContextId does not belong to this word.",
                        {"field": "primaryContextId"},
                    )
                updates["primary_context_id"] = body.primaryContextId

        if "pinyinOverride" in provided:
            override = body.pinyinOverride.strip() if body.pinyinOverride else None
            py_data = get_pinyin_data(word_id, override)
            dict_info = lookup_dictionary(word_id, py_data["pinyin"])
            updates["pinyin_override"] = override
            updates["pinyin"] = py_data["pinyin"]
            updates["syllables_json"] = json.dumps(py_data["syllables"], ensure_ascii=False)
            updates["dictionary_json"] = json.dumps(dict_info, ensure_ascii=False)

        if "usageNote" in provided and body.usageNote is not None:
            updates["usage_note"] = body.usageNote.strip()

        if "archived" in provided and body.archived is not None:
            new_archived = 1 if body.archived else 0
            if new_archived != int(word_row["archived"]):
                updates["archived"] = new_archived
                needs_recompute = True

        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await conn.execute(
            f"UPDATE words SET {set_clause} WHERE id = ?",
            [*updates.values(), word_id],
        )

        if needs_recompute:
            await recompute_all_rankings(conn)

        new_ver = await increment_dataset_version(conn)

        updated_cur = await conn.execute(
            "SELECT id, pinyin, pinyin_override, usage_note, primary_context_id, archived, updated_at "
            "FROM words WHERE id = ?",
            (word_id,),
        )
        updated = await updated_cur.fetchone()

    return {
        "word": {
            "id": updated["id"],
            "pinyin": updated["pinyin"],
            "pinyinOverride": updated["pinyin_override"],
            "usageNote": updated["usage_note"],
            "primaryContextId": updated["primary_context_id"],
            "archived": bool(updated["archived"]),
            "updatedAt": int(updated["updated_at"]),
        },
        "datasetVersion": new_ver,
    }


@router.delete("/words/{word_id}")
async def delete_word(
    word_id: str,
    hard: bool = Query(default=False),
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Soft-archive a word (or hard-delete with `?hard=true`)."""
    now = now_ms()
    async with write_transaction() as conn:
        w_cur = await conn.execute("SELECT id FROM words WHERE id = ?", (word_id,))
        if await w_cur.fetchone() is None:
            raise ApiError(404, "NOT_FOUND", f"Word '{word_id}' not found.")

        if hard:
            await conn.execute("DELETE FROM words WHERE id = ?", (word_id,))
        else:
            await conn.execute(
                "UPDATE words SET archived = 1, updated_at = ? WHERE id = ?",
                (now, word_id),
            )

        await recompute_all_rankings(conn)
        new_ver = await increment_dataset_version(conn)

    return {
        "deleted": True,
        "hard": hard,
        "wordId": word_id,
        "datasetVersion": new_ver,
    }


@router.patch("/contexts/{context_id}")
async def patch_context(
    context_id: int,
    body: PatchContextRequest,
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Update a single encounter's metadata, context text, or polyphone pinyin override."""
    provided = body.model_fields_set
    if not provided:
        raise ApiError(400, "VALIDATION_ERROR", "No fields provided to update.")

    async with write_transaction() as conn:
        c_cur = await conn.execute("SELECT * FROM word_contexts WHERE id = ?", (context_id,))
        ctx_row = await c_cur.fetchone()
        if ctx_row is None:
            raise ApiError(404, "NOT_FOUND", f"Context {context_id} not found.")

        word_id = str(ctx_row["word_id"])
        updates: dict[str, Any] = {}

        if "sourceTitle" in provided and body.sourceTitle is not None:
            title = body.sourceTitle.strip()
            if not title:
                raise ApiError(422, "VALIDATION_ERROR", "sourceTitle cannot be empty.")
            updates["source_title"] = title

        if "sourceAuthor" in provided:
            updates["source_author"] = body.sourceAuthor.strip() if body.sourceAuthor else None

        if "sourceUrl" in provided:
            updates["source_url"] = _validate_http_url(body.sourceUrl)

        new_prev = normalize_text(body.prev.strip()) if ("prev" in provided and body.prev is not None) else ctx_row["prev_context"]
        new_next = normalize_text(body.next.strip()) if ("next" in provided and body.next is not None) else ctx_row["next_context"]

        if "prev" in provided and body.prev is not None:
            updates["prev_context"] = new_prev
        if "next" in provided and body.next is not None:
            updates["next_context"] = new_next

        full_input: str | None = None
        if "fullContext" in provided and body.fullContext is not None:
            full_input = body.fullContext
        elif "full" in provided and body.full is not None:
            full_input = body.full

        if full_input is not None:
            norm_full = normalize_text(full_input.strip())
            if "prev" not in provided and "next" not in provided:
                parts = split_context_around_word(norm_full, word_id)
                updates["prev_context"] = parts["prev"]
                updates["next_context"] = parts["next"]
                updates["full_context"] = parts["full"]
            else:
                updates["full_context"] = norm_full
        elif "prev" in provided or "next" in provided:
            updates["full_context"] = f"{new_prev}{word_id}{new_next}"

        if "contextMeaning" in provided:
            updates["context_meaning"] = body.contextMeaning.strip() if body.contextMeaning else None

        if "pinyinOverride" in provided:
            override = body.pinyinOverride.strip() if body.pinyinOverride else None
            if override:
                py_data = get_pinyin_data(word_id, override)
                updates["pinyin_override"] = override
                updates["syllables_json"] = json.dumps(py_data["syllables"], ensure_ascii=False)
            else:
                updates["pinyin_override"] = None
                updates["syllables_json"] = None

        if "videoTimestampSec" in provided:
            updates["video_timestamp_sec"] = body.videoTimestampSec

        if updates:
            set_clause = ", ".join(f"{col} = ?" for col in updates)
            await conn.execute(
                f"UPDATE word_contexts SET {set_clause} WHERE id = ?",
                [*updates.values(), context_id],
            )
            await conn.execute("UPDATE words SET updated_at = ? WHERE id = ?", (now_ms(), word_id))
            new_ver = await increment_dataset_version(conn)
        else:
            new_ver = await increment_dataset_version(conn)

        updated_cur = await conn.execute("SELECT * FROM word_contexts WHERE id = ?", (context_id,))
        u = await updated_cur.fetchone()
        w_py_cur = await conn.execute(
            "SELECT pinyin, syllables_json FROM words WHERE id = ?", (word_id,)
        )
        w_py_row = await w_py_cur.fetchone()

    if u["pinyin_override"]:
        py_data = get_pinyin_data(word_id, u["pinyin_override"])
        ctx_pinyin = py_data["pinyin"]
        try:
            ctx_syllables = json.loads(u["syllables_json"]) if u["syllables_json"] else py_data["syllables"]
        except ValueError:
            ctx_syllables = py_data["syllables"]
    else:
        ctx_pinyin = (w_py_row["pinyin"] if w_py_row else "") or ""
        try:
            ctx_syllables = json.loads(w_py_row["syllables_json"]) if (w_py_row and w_py_row["syllables_json"]) else []
        except ValueError:
            ctx_syllables = []

    return {
        "context": {
            "id": int(u["id"]),
            "wordId": u["word_id"],
            "sourceType": u["source_type"],
            "sourceTitle": u["source_title"],
            "sourceAuthor": u["source_author"],
            "sourceUrl": u["source_url"],
            "prev": u["prev_context"],
            "matchedText": u["matched_text"],
            "next": u["next_context"],
            "full": u["full_context"],
            "contextMeaning": u["context_meaning"],
            "pinyinOverride": u["pinyin_override"],
            "pinyin": ctx_pinyin,
            "syllables": ctx_syllables,
            "videoTimestampSec": u["video_timestamp_sec"],
            "capturedAt": int(u["captured_at"]),
        },
        "datasetVersion": new_ver,
    }


@router.delete("/contexts/{context_id}")
async def delete_context(
    context_id: int,
    _auth: AuthContext = Depends(require_csrf),
) -> dict[str, Any]:
    """Delete an encounter without affecting the word or its SRS schedule.

    If the deleted context was `words.primary_context_id`, atomically promotes
    the oldest remaining non-empty context (or newest remaining context, else NULL).
    """
    now = now_ms()
    async with write_transaction() as conn:
        c_cur = await conn.execute(
            "SELECT id, word_id FROM word_contexts WHERE id = ?",
            (context_id,),
        )
        ctx = await c_cur.fetchone()
        if ctx is None:
            raise ApiError(404, "NOT_FOUND", f"Context {context_id} not found.")

        word_id = str(ctx["word_id"])

        w_cur = await conn.execute(
            "SELECT primary_context_id FROM words WHERE id = ?",
            (word_id,),
        )
        word_row = await w_cur.fetchone()
        old_primary_id = word_row["primary_context_id"] if word_row else None

        await conn.execute("DELETE FROM word_contexts WHERE id = ?", (context_id,))

        new_primary_id = old_primary_id
        if old_primary_id == context_id:
            rem_cur = await conn.execute(
                "SELECT id, full_context, captured_at FROM word_contexts WHERE word_id = ?",
                (word_id,),
            )
            remaining = [dict(r) for r in await rem_cur.fetchall()]
            promoted = _select_primary_context(remaining, None)
            new_primary_id = int(promoted["id"]) if promoted else None
            await conn.execute(
                "UPDATE words SET primary_context_id = ?, updated_at = ? WHERE id = ?",
                (new_primary_id, now, word_id),
            )
        else:
            await conn.execute("UPDATE words SET updated_at = ? WHERE id = ?", (now, word_id))

        new_ver = await increment_dataset_version(conn)

    return {
        "deleted": True,
        "contextId": context_id,
        "wordId": word_id,
        "newPrimaryContextId": new_primary_id,
        "datasetVersion": new_ver,
    }
