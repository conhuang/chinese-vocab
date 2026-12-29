"""Native KOReader plugin (`moci.koplugin`) direct vocabulary push sync service.

Accepts word lists read directly from KOReader's `vocabulary_builder.sqlite3` on
the Kobo device and applies the exact same strictly additive-only import rules as
Dropbox delta sync:
- Validates payload bounds (max 5000 items per push) and skips non-CJK/empty words.
- Normalizes Traditional Chinese headwords and contexts to Simplified via OpenCC `tw2s`.
- Never resurrects `archived = 1` words (counts them in `skippedArchived`).
- Deduplicates contexts via SHA-256 `dedup_hash` (`source_type = 'kobo'`).
- Inserts new words with immediate CC-CEDICT + `wordfreq` + `pypinyin` provisional
  scoring (`enrichment_status = 'pending'`).
- NEVER creates, modifies, or deletes MoCi `srs_state` rows.
- Recomputes priority rankings and increments `dataset_version` inside one
  serialized `BEGIN IMMEDIATE` transaction.
- Logs an audit row in `sync_runs` with `source = 'kobo_plugin'`.
- Calls `enqueue_enrichment()` if any new words were added.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from backend.db import (
    increment_dataset_version,
    next_word_seq,
    now_ms,
    write_transaction,
)
from backend.scoring import (
    clean_context,
    compute_dedup_hash,
    compute_provisional_word_fields,
    extract_cjk_chars,
    normalize_text,
    normalize_word,
    recompute_all_rankings,
)
from backend.services.enrichment import enqueue_enrichment

logger = logging.getLogger("moci.kobo_plugin_sync")

SYNC_SOURCE_KOBO_PLUGIN = "kobo_plugin"
MAX_KOBO_PLUGIN_WORDS = 5000


class KoboPluginSyncValidationError(ValueError):
    """Raised when a Kobo plugin push payload fails validation."""


def _safe_int(val: Any, default: int | None = 0) -> int | None:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


async def import_kobo_plugin_words(
    words: list[dict[str, Any]],
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Import words pushed directly by `moci.koplugin` from KOReader's SQLite DB."""
    if not isinstance(words, list):
        raise KoboPluginSyncValidationError("Payload 'words' must be a list.")
    if len(words) > MAX_KOBO_PLUGIN_WORDS:
        raise KoboPluginSyncValidationError(
            f"Too many words in a single push ({len(words)} > {MAX_KOBO_PLUGIN_WORDS})."
        )

    total_received = len(words)
    started_at = now_ms()
    words_added = 0
    contexts_added = 0
    skipped_archived = 0
    should_enqueue_enrichment = False
    pending_enrichment = 0
    run_id = 0

    try:
        async with write_transaction(db_path) as wconn:
            w_cur = await wconn.execute(
                "SELECT id, archived, enrichment_status, primary_context_id FROM words"
            )
            existing_words = {row["id"]: dict(row) for row in await w_cur.fetchall()}

            ctx_cur = await wconn.execute("SELECT id, dedup_hash FROM word_contexts")
            existing_hashes = {
                row["dedup_hash"]: int(row["id"]) for row in await ctx_cur.fetchall()
            }

            next_seq = await next_word_seq(wconn)
            ts = now_ms()

            for item in words:
                if not isinstance(item, dict):
                    continue

                raw_word_val = item.get("word")
                if not isinstance(raw_word_val, str):
                    continue
                raw_word = raw_word_val.strip()
                if not raw_word or not extract_cjk_chars(raw_word):
                    continue

                word_id = normalize_word(raw_word)
                if not word_id or not extract_cjk_chars(word_id):
                    continue

                existing = existing_words.get(word_id)
                if existing is not None and int(existing["archived"]) == 1:
                    skipped_archived += 1
                    continue

                raw_book = item.get("book")
                if raw_book is None:
                    raw_book = item.get("book_title")
                book_title = str(raw_book or "").strip() or "Unknown Book"

                raw_prev = (
                    item.get("prevContext")
                    if item.get("prevContext") is not None
                    else item.get("prev_context")
                )
                raw_next = (
                    item.get("nextContext")
                    if item.get("nextContext") is not None
                    else item.get("next_context")
                )
                prev_norm = normalize_text(str(raw_prev or ""))
                next_norm = normalize_text(str(raw_next or ""))
                cleaned = clean_context(prev_norm, word_id, next_norm)

                dedup_hash = compute_dedup_hash("kobo", word_id, book_title, cleaned["full"])

                create_sec = (
                    _safe_int(
                        item.get("createTime")
                        if "createTime" in item
                        else item.get("create_time"),
                        0,
                    )
                    or 0
                )
                review_time = _safe_int(
                    item.get("reviewTime")
                    if "reviewTime" in item
                    else item.get("review_time"),
                    None,
                )
                due_time = (
                    _safe_int(
                        item.get("dueTime") if "dueTime" in item else item.get("due_time"),
                        0,
                    )
                    or 0
                )
                review_count = (
                    _safe_int(
                        item.get("reviewCount")
                        if "reviewCount" in item
                        else item.get("review_count"),
                        0,
                    )
                    or 0
                )
                streak_count = (
                    _safe_int(
                        item.get("streakCount")
                        if "streakCount" in item
                        else item.get("streak_count"),
                        0,
                    )
                    or 0
                )
                captured_at_ms = create_sec * 1000 if create_sec > 0 else ts

                if existing is None:
                    prov = compute_provisional_word_fields(word_id)
                    await wconn.execute(
                        "INSERT INTO words "
                        "(id, word, seq, pinyin, syllables_json, zipf, char_zipf, "
                        " priority_score, priority_tier, score_breakdown_json, "
                        " dictionary_json, enrichment_status, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                        (
                            word_id,
                            word_id,
                            next_seq,
                            prov["pinyin"],
                            prov["syllables_json"],
                            prov["zipf"],
                            prov["char_zipf"],
                            prov["priority_score"],
                            prov["priority_tier"],
                            prov["score_breakdown_json"],
                            prov["dictionary_json"],
                            captured_at_ms,
                            ts,
                        ),
                    )
                    next_seq += 1
                    words_added += 1
                    should_enqueue_enrichment = True
                    existing = {
                        "id": word_id,
                        "archived": 0,
                        "enrichment_status": "pending",
                        "primary_context_id": None,
                    }
                    existing_words[word_id] = existing

                existing_ctx_id = existing_hashes.get(dedup_hash)
                if existing_ctx_id is not None:
                    # Update ONLY informational KOReader metadata; NEVER touch srs_state
                    await wconn.execute(
                        "UPDATE word_contexts "
                        "SET koreader_create_time = ?, koreader_review_time = ?, "
                        "    koreader_due_time = ?, koreader_review_count = ?, "
                        "    koreader_streak_count = ? "
                        "WHERE id = ?",
                        (
                            create_sec,
                            review_time,
                            due_time,
                            review_count,
                            streak_count,
                            existing_ctx_id,
                        ),
                    )
                else:
                    ctx_enrich_status = (
                        "pending"
                        if existing["enrichment_status"] == "ready"
                        and cleaned["full"].strip()
                        else "ready"
                    )
                    ins_cur = await wconn.execute(
                        "INSERT INTO word_contexts "
                        "(word_id, source_type, source_title, prev_context, matched_text, "
                        " next_context, full_context, context_enrichment_status, "
                        " koreader_create_time, koreader_review_time, koreader_due_time, "
                        " koreader_review_count, koreader_streak_count, dedup_hash, captured_at) "
                        "VALUES (?, 'kobo', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            word_id,
                            book_title,
                            cleaned["prev"],
                            raw_word,
                            cleaned["next"],
                            cleaned["full"],
                            ctx_enrich_status,
                            create_sec,
                            review_time,
                            due_time,
                            review_count,
                            streak_count,
                            dedup_hash,
                            captured_at_ms,
                        ),
                    )
                    new_ctx_id = int(ins_cur.lastrowid)
                    existing_hashes[dedup_hash] = new_ctx_id
                    contexts_added += 1

                    if existing["primary_context_id"] is None:
                        await wconn.execute(
                            "UPDATE words SET primary_context_id = ?, updated_at = ? WHERE id = ?",
                            (new_ctx_id, ts, word_id),
                        )
                        existing["primary_context_id"] = new_ctx_id

            if words_added > 0 or contexts_added > 0:
                await recompute_all_rankings(wconn)
                await increment_dataset_version(wconn)

            pend_cur = await wconn.execute(
                "SELECT COUNT(*) AS cnt FROM words "
                "WHERE archived = 0 AND enrichment_status IN ('pending', 'enriching')"
            )
            pend_row = await pend_cur.fetchone()
            pending_enrichment = int(pend_row["cnt"]) if pend_row is not None else 0

            finished_at = now_ms()
            run_cur = await wconn.execute(
                "INSERT INTO sync_runs "
                "(source, status, words_added, contexts_added, started_at, finished_at) "
                "VALUES (?, 'success', ?, ?, ?, ?)",
                (
                    SYNC_SOURCE_KOBO_PLUGIN,
                    words_added,
                    contexts_added,
                    started_at,
                    finished_at,
                ),
            )
            run_id = int(run_cur.lastrowid)

    except Exception as exc:
        err_msg = str(exc)[:500]
        try:
            async with write_transaction(db_path) as err_conn:
                await err_conn.execute(
                    "INSERT INTO sync_runs "
                    "(source, status, words_added, contexts_added, error_message, started_at, finished_at) "
                    "VALUES (?, 'failed', 0, 0, ?, ?, ?)",
                    (SYNC_SOURCE_KOBO_PLUGIN, err_msg, started_at, now_ms()),
                )
        except Exception:
            logger.exception("Failed to log kobo_plugin failed sync_run")
        raise

    if should_enqueue_enrichment:
        enqueue_enrichment()

    return {
        "runId": run_id,
        "status": "success",
        "wordsAdded": words_added,
        "contextsAdded": contexts_added,
        "skippedArchived": skipped_archived,
        "totalReceived": total_received,
        "pendingEnrichment": pending_enrichment,
    }
