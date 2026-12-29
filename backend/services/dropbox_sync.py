"""Dropbox Kobo KOReader delta sync service.

Implements SPEC §7.1:
- Dropbox OAuth2 refresh-token exchange via `httpx.AsyncClient`.
- Non-blocking per-loop `asyncio.Lock` mutex (concurrent trigger raises
  `SyncInProgressError` -> HTTP 409 Conflict with active `runId`).
- `get_metadata` `content_hash` no-op check -> logs `sync_runs.status = 'skipped'`
  with zero download and zero Gemini calls.
- 50 MB download size cap (checked against metadata AND while streaming).
- Temp file always removed in `finally`, verified with `PRAGMA quick_check` and
  presence of `vocabulary` and `title` tables before read-only import.
- Strictly additive-only import: skips `archived = 1` words, computes `dedup_hash`,
  inserts new words as `enrichment_status = 'pending'` with immediate CC-CEDICT +
  `wordfreq` + `pypinyin` provisional scoring, enqueues enrichment, and NEVER
  touches MoCi `srs_state`.
- Detects revoked/invalid refresh token (`invalid_grant`), records actionable
  failure + app_meta flag so background retries pause and UI shows a banner.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import weakref
from pathlib import Path
from typing import Any

import httpx

from backend.config import get_settings
from backend.db import (
    get_app_meta,
    get_read_conn,
    increment_dataset_version,
    next_word_seq,
    now_ms,
    set_app_meta,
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
from backend.services.enrichment import enqueue_enrichment, is_enrichment_worker_active

logger = logging.getLogger("moci.dropbox_sync")

DROPBOX_TOKEN_URL = "https://api.dropboxapi.com/oauth2/token"
DROPBOX_METADATA_URL = "https://api.dropboxapi.com/2/files/get_metadata"
DROPBOX_DOWNLOAD_URL = "https://content.dropboxapi.com/2/files/download"

SYNC_SOURCE_KOBO = "dropbox_kobo"
MAX_DROPBOX_DOWNLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
REVOKED_TOKEN_META_KEY = "dropbox_auth_revoked_token_hash"

_sync_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)
_active_run_ids: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, int | None] = (
    weakref.WeakKeyDictionary()
)


class SyncInProgressError(RuntimeError):
    """Raised when a Dropbox sync is already running."""

    def __init__(self, run_id: int | None = None) -> None:
        super().__init__("A Dropbox sync is already in progress.")
        self.run_id = run_id


class DropboxNotConfiguredError(RuntimeError):
    """Raised when required Dropbox credentials are missing."""


class DropboxAuthRevokedError(RuntimeError):
    """Raised when Dropbox rejects the refresh token with `invalid_grant`."""


class DropboxSyncError(RuntimeError):
    """Raised for operational Dropbox sync failures (size cap, corrupt DB, HTTP errors)."""


def _get_sync_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _sync_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _sync_locks[loop] = lock
    return lock


def _get_active_run_id() -> int | None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return _active_run_ids.get(loop)


def _set_active_run_id(run_id: int | None) -> None:
    loop = asyncio.get_running_loop()
    _active_run_ids[loop] = run_id


def _hash_refresh_token(refresh_token: str) -> str:
    return hashlib.sha256(refresh_token.strip().encode("utf-8")).hexdigest()


async def is_dropbox_token_revoked(db_path: Path | None = None) -> bool:
    """Return True if the currently configured refresh token was marked revoked."""
    settings = get_settings()
    if not settings.dropbox_configured:
        return False
    current_hash = _hash_refresh_token(settings.dropbox_refresh_token)
    async with get_read_conn(db_path) as conn:
        stored = await get_app_meta(conn, REVOKED_TOKEN_META_KEY, "")
    return bool(stored and stored == current_hash)


async def _exchange_refresh_token(
    client: httpx.AsyncClient,
    *,
    refresh_token: str,
    app_key: str,
    app_secret: str,
) -> str:
    resp = await client.post(
        DROPBOX_TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": app_key,
            "client_secret": app_secret,
        },
    )
    if resp.status_code == 200:
        payload = resp.json()
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise DropboxSyncError("Dropbox OAuth response missing access_token.")
        return access_token

    body_text = resp.text[:400]
    err_code = ""
    try:
        err_json = resp.json()
        err_code = str(err_json.get("error") or "")
    except Exception:
        pass

    if resp.status_code in (400, 401) and (
        err_code == "invalid_grant" or "invalid_grant" in body_text.lower() or "revoked" in body_text.lower()
    ):
        raise DropboxAuthRevokedError(
            "dropbox_auth_revoked: Dropbox refresh token was revoked or is invalid. "
            "Re-authorize in Dropbox and update DROPBOX_REFRESH_TOKEN."
        )

    raise DropboxSyncError(f"Dropbox OAuth token refresh failed (HTTP {resp.status_code}): {body_text}")


async def _get_remote_metadata(
    client: httpx.AsyncClient, access_token: str, vocab_path: str
) -> dict[str, Any]:
    resp = await client.post(
        DROPBOX_METADATA_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        json={"path": vocab_path},
    )
    if resp.status_code == 200:
        data = resp.json()
        if not isinstance(data, dict):
            raise DropboxSyncError("Unexpected Dropbox metadata response.")
        return data
    if resp.status_code == 401:
        raise DropboxAuthRevokedError(
            "dropbox_auth_revoked: Dropbox rejected access token (HTTP 401)."
        )
    raise DropboxSyncError(
        f"Dropbox get_metadata failed (HTTP {resp.status_code}): {resp.text[:300]}"
    )


async def _download_to_temp_file(
    client: httpx.AsyncClient,
    access_token: str,
    vocab_path: str,
    dest_path: Path,
    *,
    max_bytes: int = MAX_DROPBOX_DOWNLOAD_BYTES,
) -> int:
    api_arg = json.dumps({"path": vocab_path}, ensure_ascii=True)
    total = 0
    async with client.stream(
        "POST",
        DROPBOX_DOWNLOAD_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Dropbox-API-Arg": api_arg,
        },
    ) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", errors="replace")[:300]
            if resp.status_code == 401:
                raise DropboxAuthRevokedError(
                    "dropbox_auth_revoked: Dropbox download rejected token (HTTP 401)."
                )
            raise DropboxSyncError(
                f"Dropbox file download failed (HTTP {resp.status_code}): {body}"
            )
        with dest_path.open("wb") as f:
            async for chunk in resp.aiter_bytes(chunk_size=64 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise DropboxSyncError(
                        f"Downloaded file exceeded {max_bytes // (1024 * 1024)} MB size limit."
                    )
                f.write(chunk)
    return total


def _read_and_validate_koreader_sqlite(sqlite_path: Path) -> list[dict[str, Any]]:
    """Validate SQLite integrity + required KOReader tables and read rows read-only."""
    if not sqlite_path.exists() or sqlite_path.stat().st_size == 0:
        raise DropboxSyncError("Downloaded SQLite file is empty.")

    uri = f"file:{sqlite_path.as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        raise DropboxSyncError(f"Corrupt or unreadable SQLite file: {exc}") from exc

    try:
        try:
            check_rows = conn.execute("PRAGMA quick_check").fetchall()
        except sqlite3.Error as exc:
            raise DropboxSyncError(f"SQLite quick_check failed: {exc}") from exc

        if not check_rows or [r[0] for r in check_rows] != ["ok"]:
            raise DropboxSyncError(
                f"SQLite integrity quick_check failed: {[tuple(r) for r in check_rows][:3]}"
            )

        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('vocabulary', 'title')"
        ).fetchall()
        found_tables = {r["name"] for r in table_rows}
        missing = {"vocabulary", "title"} - found_tables
        if missing:
            raise DropboxSyncError(
                f"Invalid KOReader database: missing required table(s): {', '.join(sorted(missing))}"
            )

        rows = conn.execute(
            "SELECT v.word, v.create_time, v.review_time, v.due_time, "
            "       v.review_count, v.prev_context, v.next_context, v.streak_count, "
            "       COALESCE(t.name, 'Unknown Book') AS book_title "
            "FROM vocabulary v "
            "LEFT JOIN title t ON v.title_id = t.id "
            "ORDER BY v.create_time ASC"
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error as exc:
        raise DropboxSyncError(f"Error querying KOReader database: {exc}") from exc
    finally:
        conn.close()


def _format_sync_run_row(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "source": str(row["source"]),
        "remoteRev": row["remote_rev"],
        "remoteContentHash": row["remote_content_hash"],
        "status": str(row["status"]),
        "wordsAdded": int(row["words_added"] or 0),
        "contextsAdded": int(row["contexts_added"] or 0),
        "errorMessage": row["error_message"],
        "startedAt": int(row["started_at"]),
        "finishedAt": int(row["finished_at"]) if row["finished_at"] is not None else None,
    }


async def sync_dropbox_kobo(
    force: bool = False,
    *,
    db_path: Path | None = None,
    client: httpx.AsyncClient | None = None,
    max_download_bytes: int = MAX_DROPBOX_DOWNLOAD_BYTES,
) -> dict[str, Any]:
    """Perform a Dropbox KOReader `vocabulary_builder.sqlite3` delta sync."""
    settings = get_settings()
    if not settings.dropbox_configured:
        raise DropboxNotConfiguredError(
            "Dropbox credentials are not configured. Set DROPBOX_APP_KEY, "
            "DROPBOX_APP_SECRET, and DROPBOX_REFRESH_TOKEN."
        )

    lock = _get_sync_lock()
    if lock.locked():
        raise SyncInProgressError(_get_active_run_id())

    async with lock:
        started_at = now_ms()
        async with write_transaction(db_path) as wconn:
            cur = await wconn.execute(
                "INSERT INTO sync_runs (source, status, words_added, contexts_added, started_at) "
                "VALUES (?, 'running', 0, 0, ?)",
                (SYNC_SOURCE_KOBO, started_at),
            )
            run_id = int(cur.lastrowid)
        _set_active_run_id(run_id)

        own_client = client is None
        http_client = client if client is not None else httpx.AsyncClient(timeout=60.0)
        tmp_path: Path | None = None
        remote_rev: str | None = None
        remote_hash: str | None = None

        try:
            # 1. Exchange refresh token for short-lived access token
            access_token = await _exchange_refresh_token(
                http_client,
                refresh_token=settings.dropbox_refresh_token,
                app_key=settings.dropbox_app_key,
                app_secret=settings.dropbox_app_secret,
            )

            # Clear revoked flag if token exchange succeeded
            async with write_transaction(db_path) as wconn:
                await set_app_meta(wconn, REVOKED_TOKEN_META_KEY, "")

            # 2. Fetch remote metadata & check content_hash + size cap
            meta = await _get_remote_metadata(
                http_client, access_token, settings.dropbox_vocab_path
            )
            remote_rev = meta.get("rev") if isinstance(meta.get("rev"), str) else None
            remote_hash = (
                meta.get("content_hash") if isinstance(meta.get("content_hash"), str) else None
            )
            remote_size = int(meta.get("size") or 0)

            if remote_size > max_download_bytes:
                raise DropboxSyncError(
                    f"Remote file exceeds {max_download_bytes // (1024 * 1024)} MB size limit "
                    f"({remote_size} bytes)."
                )

            if not force and remote_hash:
                async with get_read_conn(db_path) as rconn:
                    prev_cur = await rconn.execute(
                        "SELECT remote_content_hash FROM sync_runs "
                        "WHERE source = ? AND status = 'success' "
                        "ORDER BY id DESC LIMIT 1",
                        (SYNC_SOURCE_KOBO,),
                    )
                    prev_row = await prev_cur.fetchone()
                if prev_row is not None and prev_row["remote_content_hash"] == remote_hash:
                    finished_at = now_ms()
                    async with write_transaction(db_path) as wconn:
                        await wconn.execute(
                            "UPDATE sync_runs "
                            "SET status = 'skipped', remote_rev = ?, remote_content_hash = ?, "
                            "    finished_at = ? "
                            "WHERE id = ?",
                            (remote_rev, remote_hash, finished_at, run_id),
                        )
                    return {
                        "id": run_id,
                        "source": SYNC_SOURCE_KOBO,
                        "remoteRev": remote_rev,
                        "remoteContentHash": remote_hash,
                        "status": "skipped",
                        "wordsAdded": 0,
                        "contextsAdded": 0,
                        "errorMessage": None,
                        "startedAt": started_at,
                        "finishedAt": finished_at,
                        "dropboxTokenRevoked": False,
                        "authRevoked": False,
                    }

            # 3. Stream-download to temp file with strict byte cap + guaranteed cleanup
            fd, tmp_str = tempfile.mkstemp(prefix="moci-kobo-", suffix=".sqlite3")
            os.close(fd)
            tmp_path = Path(tmp_str)

            await _download_to_temp_file(
                http_client,
                access_token,
                settings.dropbox_vocab_path,
                tmp_path,
                max_bytes=max_download_bytes,
            )

            # 4. Validate SQLite integrity & read rows off the event loop
            kobo_rows = await asyncio.to_thread(_read_and_validate_koreader_sqlite, tmp_path)

            # 5. Strictly additive-only delta import inside ONE BEGIN IMMEDIATE transaction
            words_added = 0
            contexts_added = 0
            should_enqueue_enrichment = False
            ts = now_ms()

            async with write_transaction(db_path) as wconn:
                w_cur = await wconn.execute(
                    "SELECT id, archived, enrichment_status, primary_context_id FROM words"
                )
                existing_words = {row["id"]: dict(row) for row in await w_cur.fetchall()}

                ctx_cur = await wconn.execute("SELECT id, dedup_hash FROM word_contexts")
                existing_hashes = {row["dedup_hash"]: int(row["id"]) for row in await ctx_cur.fetchall()}

                next_seq = await next_word_seq(wconn)

                for row in kobo_rows:
                    raw_word = str(row.get("word") or "").strip()
                    if not raw_word or not extract_cjk_chars(raw_word):
                        continue

                    word_id = normalize_word(raw_word)
                    if not word_id or not extract_cjk_chars(word_id):
                        continue

                    existing = existing_words.get(word_id)
                    if existing is not None and int(existing["archived"]) == 1:
                        # Never resurrect archived Kobo words on sync (SPEC §4.2 & §7.1)
                        continue

                    book_title = str(row.get("book_title") or "").strip() or "Unknown Book"
                    prev_norm = normalize_text(str(row.get("prev_context") or ""))
                    next_norm = normalize_text(str(row.get("next_context") or ""))
                    cleaned = clean_context(prev_norm, word_id, next_norm)

                    dedup_hash = compute_dedup_hash("kobo", word_id, book_title, cleaned["full"])

                    create_sec = int(row.get("create_time") or 0)
                    review_time = (
                        int(row["review_time"]) if row.get("review_time") is not None else None
                    )
                    due_time = int(row.get("due_time") or 0)
                    review_count = int(row.get("review_count") or 0)
                    streak_count = int(row.get("streak_count") or 0)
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
                            if existing["enrichment_status"] == "ready" and cleaned["full"].strip()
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

                finished_at = now_ms()
                await wconn.execute(
                    "UPDATE sync_runs "
                    "SET status = 'success', remote_rev = ?, remote_content_hash = ?, "
                    "    words_added = ?, contexts_added = ?, finished_at = ? "
                    "WHERE id = ?",
                    (remote_rev, remote_hash, words_added, contexts_added, finished_at, run_id),
                )

            if should_enqueue_enrichment:
                enqueue_enrichment()

            return {
                "id": run_id,
                "source": SYNC_SOURCE_KOBO,
                "remoteRev": remote_rev,
                "remoteContentHash": remote_hash,
                "status": "success",
                "wordsAdded": words_added,
                "contextsAdded": contexts_added,
                "errorMessage": None,
                "startedAt": started_at,
                "finishedAt": finished_at,
                "dropboxTokenRevoked": False,
                "authRevoked": False,
            }

        except DropboxAuthRevokedError as exc:
            finished_at = now_ms()
            err_msg = str(exc)
            token_hash = _hash_refresh_token(settings.dropbox_refresh_token)
            async with write_transaction(db_path) as wconn:
                await set_app_meta(wconn, REVOKED_TOKEN_META_KEY, token_hash)
                await wconn.execute(
                    "UPDATE sync_runs "
                    "SET status = 'failed', remote_rev = ?, remote_content_hash = ?, "
                    "    error_message = ?, finished_at = ? "
                    "WHERE id = ?",
                    (remote_rev, remote_hash, err_msg, finished_at, run_id),
                )
            logger.warning("Dropbox auth revoked during sync run %s: %s", run_id, err_msg)
            return {
                "id": run_id,
                "source": SYNC_SOURCE_KOBO,
                "remoteRev": remote_rev,
                "remoteContentHash": remote_hash,
                "status": "failed",
                "wordsAdded": 0,
                "contextsAdded": 0,
                "errorMessage": err_msg,
                "startedAt": started_at,
                "finishedAt": finished_at,
                "dropboxTokenRevoked": True,
                "authRevoked": True,
            }

        except Exception as exc:
            finished_at = now_ms()
            err_msg = str(exc)[:500]
            async with write_transaction(db_path) as wconn:
                await wconn.execute(
                    "UPDATE sync_runs "
                    "SET status = 'failed', remote_rev = ?, remote_content_hash = ?, "
                    "    error_message = ?, finished_at = ? "
                    "WHERE id = ?",
                    (remote_rev, remote_hash, err_msg, finished_at, run_id),
                )
            logger.error("Dropbox sync run %s failed: %s", run_id, err_msg)
            return {
                "id": run_id,
                "source": SYNC_SOURCE_KOBO,
                "remoteRev": remote_rev,
                "remoteContentHash": remote_hash,
                "status": "failed",
                "wordsAdded": 0,
                "contextsAdded": 0,
                "errorMessage": err_msg,
                "startedAt": started_at,
                "finishedAt": finished_at,
                "dropboxTokenRevoked": False,
                "authRevoked": False,
            }

        finally:
            _set_active_run_id(None)
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            if own_client:
                await http_client.aclose()


async def get_sync_status(db_path: Path | None = None) -> dict[str, Any]:
    """Return latest sync runs, enrichment queue counts, and Dropbox/worker status."""
    settings = get_settings()
    async with get_read_conn(db_path) as conn:
        runs_cur = await conn.execute(
            "SELECT * FROM sync_runs WHERE source = ? ORDER BY id DESC LIMIT 5",
            (SYNC_SOURCE_KOBO,),
        )
        run_rows = await runs_cur.fetchall()

        counts_cur = await conn.execute(
            "SELECT enrichment_status, COUNT(*) AS cnt "
            "FROM words WHERE archived = 0 "
            "GROUP BY enrichment_status"
        )
        counts_map = {row["enrichment_status"]: int(row["cnt"]) for row in await counts_cur.fetchall()}

        revoked_hash = await get_app_meta(conn, REVOKED_TOKEN_META_KEY, "")

    recent_runs = [_format_sync_run_row(r) for r in run_rows]
    last_run = recent_runs[0] if recent_runs else None

    token_revoked = False
    if settings.dropbox_configured and revoked_hash:
        token_revoked = revoked_hash == _hash_refresh_token(settings.dropbox_refresh_token)

    lock_running = False
    try:
        lock_running = _get_sync_lock().locked()
    except RuntimeError:
        lock_running = False
    active_run_id = _get_active_run_id() if lock_running else None

    return {
        "lastRun": last_run,
        "recentRuns": recent_runs,
        "pendingEnrichments": counts_map.get("pending", 0),
        "enrichingCount": counts_map.get("enriching", 0),
        "failedEnrichments": counts_map.get("failed", 0),
        "dropboxConfigured": settings.dropbox_configured,
        "configured": settings.dropbox_configured,
        "dropboxTokenRevoked": token_revoked,
        "authRevoked": token_revoked,
        "running": lock_running,
        "activeRunId": active_run_id,
        "enrichmentWorkerActive": is_enrichment_worker_active(),
    }
