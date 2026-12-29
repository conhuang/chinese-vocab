"""Comprehensive unit & integration tests for MoCi Phase 2 core backend."""

from __future__ import annotations

import asyncio
import gzip
import json
import sqlite3
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient

from backend.auth import hash_passphrase, reset_rate_limiter, verify_passphrase
from backend.cli import main as cli_main
from backend.db import get_dataset_version, init_db, now_ms, open_sync_connection, write_transaction
from backend.main import create_app
from backend.migrate_phase1 import migrate_phase1
from backend.scoring import (
    compute_dedup_hash,
    compute_priority,
    compute_word_zipf,
    lookup_dictionary,
    normalize_word,
    recompute_all_rankings,
)
from backend.services.backup import (
    create_backup,
    create_offsite_backup_copy,
    decrypt_offsite_backup,
    prune_backups,
)
from backend.srs import compute_next_review, format_interval

GOLDEN_VECTORS_PATH = ROOT / "tests" / "fsrs_golden_vectors.json"


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point MoCi at an isolated temporary MOCI_DATA_DIR with auth disabled by default."""
    monkeypatch.setenv("MOCI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MOCI_ENV", "development")
    monkeypatch.setenv("MOCI_AUTH_ENABLED", "false")
    monkeypatch.delenv("MOCI_PASSPHRASE_HASH", raising=False)
    monkeypatch.delenv("MOCI_API_TOKEN", raising=False)
    monkeypatch.delenv("MOCI_COOKIE_SECURE", raising=False)
    monkeypatch.delenv("MOCI_TRUSTED_PROXY_HEADER", raising=False)
    reset_rate_limiter()
    return tmp_path


async def _seed_sample_words(db_path: Path) -> dict[str, int]:
    """Insert 1 cluster, 2 words ('犀利', '锋利'), and 3 contexts for API tests."""
    await init_db(db_path)
    ts = now_ms()
    ctx_ids: dict[str, int] = {}
    async with write_transaction(db_path) as conn:
        await conn.execute(
            "INSERT INTO semantic_clusters (id, name, zh_name, summary, contrast_guides_json, is_active, created_at, updated_at) "
            "VALUES ('clarity-sharpness', 'Sharpness', '锋利与澄澈', 'Sharpness', ?, 1, ?, ?)",
            (json.dumps([{"words": ["犀利", "锋利"], "note": "figurative vs physical"}]), ts, ts),
        )
        for seq, wid, py in [(1, "犀利", "xī lì"), (2, "锋利", "fēng lì")]:
            z, cz = compute_word_zipf(wid)
            d = lookup_dictionary(wid, py)
            await conn.execute(
                "INSERT INTO words (id, word, seq, pinyin, syllables_json, pos, meaning, context_meaning, "
                "usage_note, hsk, usefulness, register, zipf, char_zipf, cluster_id, contrast_words_json, "
                "dictionary_json, enrichment_status, archived, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, '[]', 'adj.', 'sharp', 'sharp eyes', 'note', 6, 4, 'general', ?, ?, "
                "'clarity-sharpness', ?, ?, 'ready', 0, ?, ?)",
                (
                    wid,
                    wid,
                    seq,
                    py,
                    z,
                    cz,
                    json.dumps(["锋利" if wid == "犀利" else "犀利"]),
                    json.dumps(d, ensure_ascii=False),
                    ts,
                    ts,
                ),
            )

        c1 = await conn.execute(
            "INSERT INTO word_contexts (word_id, source_type, source_title, prev_context, matched_text, next_context, "
            "full_context, context_meaning, dedup_hash, captured_at) "
            "VALUES ('犀利', 'kobo', 'Book A', '眼神', '犀利', '无比', '眼神犀利无比', 'piercing eyes', 'h1', ?)",
            (ts - 2000,),
        )
        ctx_ids["xili_1"] = int(c1.lastrowid)

        c2 = await conn.execute(
            "INSERT INTO word_contexts (word_id, source_type, source_title, prev_context, matched_text, next_context, "
            "full_context, context_meaning, dedup_hash, captured_at) "
            "VALUES ('犀利', 'text', 'BBC News', '评论很', '犀利', '。', '评论很犀利。', 'incisive commentary', 'h2', ?)",
            (ts - 1000,),
        )
        ctx_ids["xili_2"] = int(c2.lastrowid)

        c3 = await conn.execute(
            "INSERT INTO word_contexts (word_id, source_type, source_title, prev_context, matched_text, next_context, "
            "full_context, context_meaning, dedup_hash, captured_at) "
            "VALUES ('锋利', 'kobo', 'Book B', '刀刃很', '锋利', '。', '刀刃很锋利。', 'sharp blade', 'h3', ?)",
            (ts - 1500,),
        )
        ctx_ids["fengli_1"] = int(c3.lastrowid)

        await conn.execute(
            "UPDATE words SET primary_context_id = ? WHERE id = '犀利'",
            (ctx_ids["xili_1"],),
        )
        await conn.execute(
            "UPDATE words SET primary_context_id = ? WHERE id = '锋利'",
            (ctx_ids["fengli_1"],),
        )
        await recompute_all_rankings(conn)
    return ctx_ids


# ---------------------------------------------------------------------------
# 1. FSRS Golden Vectors
# ---------------------------------------------------------------------------


def test_fsrs_golden_vectors():
    data = json.loads(GOLDEN_VECTORS_PATH.read_text(encoding="utf-8"))
    vectors = data["vectors"]
    assert len(vectors) >= 30
    for v in vectors:
        actual = compute_next_review(v["wordId"], v["prev"], v["rating"], v["now"])
        assert actual == v["expected"], f"Mismatch on vector {v['name']}: {actual} != {v['expected']}"

    assert format_interval(10 / 1440) == "10m"
    assert format_interval(0.5) == "12h"
    assert format_interval(4.0) == "4d"
    assert format_interval(45.0) == "1.5mo"
    assert format_interval(365.0) == "1y"


# ---------------------------------------------------------------------------
# 2. DB Pragmas, Crash Recovery & Transaction Serialization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_db_pragmas_and_crash_recovery(isolated_env: Path):
    db_path = isolated_env / "moci.sqlite3"
    await init_db(db_path)

    # Verify PRAGMAs
    conn = open_sync_connection(db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        conn.close()

    ts = now_ms()
    async with write_transaction(db_path) as wconn:
        await wconn.execute(
            "INSERT INTO words (id, word, enrichment_status, created_at, updated_at) "
            "VALUES ('测试', '测试', 'enriching', ?, ?)",
            (ts, ts),
        )
        await wconn.execute(
            "INSERT INTO word_contexts (word_id, source_type, source_title, matched_text, "
            "context_enrichment_status, dedup_hash, captured_at) "
            "VALUES ('测试', 'kobo', 'Book', '测试', 'enriching', 'hash_recover', ?)",
            (ts,),
        )
        await wconn.execute(
            "INSERT INTO sync_runs (source, status, started_at) VALUES ('dropbox_kobo', 'running', ?)",
            (ts,),
        )

    # Re-running init_db() performs crash recovery
    recovered = await init_db(db_path)
    assert recovered == {"words_reset": 1, "contexts_reset": 1, "sync_runs_failed": 1}

    conn = open_sync_connection(db_path)
    try:
        assert conn.execute("SELECT enrichment_status FROM words WHERE id = '测试'").fetchone()[0] == "pending"
        assert conn.execute("SELECT context_enrichment_status FROM word_contexts WHERE word_id = '测试'").fetchone()[0] == "pending"
        sr = conn.execute("SELECT status, error_message, finished_at FROM sync_runs").fetchone()
        assert sr["status"] == "failed"
        assert "restart" in sr["error_message"].lower()
        assert sr["finished_at"] is not None
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_write_transaction_rollback_and_concurrency(isolated_env: Path):
    db_path = isolated_env / "moci.sqlite3"
    await init_db(db_path)

    # Rollback on exception
    with pytest.raises(RuntimeError):
        async with write_transaction(db_path) as conn:
            await conn.execute(
                "INSERT INTO app_meta (key, value) VALUES ('rollback_test', 'should_not_exist')"
            )
            raise RuntimeError("boom")

    conn = open_sync_connection(db_path)
    try:
        assert conn.execute("SELECT value FROM app_meta WHERE key = 'rollback_test'").fetchone() is None
    finally:
        conn.close()

    # Concurrent serialized write transactions
    async def bump(i: int) -> None:
        async with write_transaction(db_path) as wconn:
            await wconn.execute(
                "INSERT INTO app_meta (key, value) VALUES (?, ?)",
                (f"k_{i}", str(i)),
            )

    await asyncio.gather(*(bump(i) for i in range(20)))
    conn = open_sync_connection(db_path)
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM app_meta WHERE key LIKE 'k_%'").fetchone()[0]
        assert cnt == 20
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. Scoring, Normalization & Dedup Hashing
# ---------------------------------------------------------------------------


def test_scoring_normalization_and_dedup():
    assert normalize_word("《鋒利》") == "锋利"
    assert normalize_word(" 臺北 ") == "台北"
    assert normalize_word("「發現」") == "发现"

    # CC-CEDICT exact match vs fallback
    exact = lookup_dictionary("犀利", "xī lì")
    assert exact["exactMatch"] is True
    assert len(exact["entries"]) >= 1

    fallback = lookup_dictionary("黎曼猜想", "lí màn cāi xiǎng")
    assert fallback["exactMatch"] is False
    assert len(fallback["entries"]) >= 2

    # Dedup hash strips tracking params & uses 5-second video bucket
    h_a = compute_dedup_hash(
        "text", "犀利", "BBC", "很犀利",
        source_url="https://bbc.com/article?id=1&utm_source=x&fbclid=abc#top",
    )
    h_b = compute_dedup_hash(
        "text", "犀利", "BBC", "很犀利",
        source_url="https://bbc.com/article?id=1",
    )
    assert h_a == h_b

    hv_1 = compute_dedup_hash("video", "犀利", "YT", "ctx", video_id="dQw4w9WgXcQ", video_timestamp_sec=12)
    hv_2 = compute_dedup_hash("video", "犀利", "YT", "ctx", video_id="dQw4w9WgXcQ", video_timestamp_sec=14)
    hv_3 = compute_dedup_hash("video", "犀利", "YT", "ctx", video_id="dQw4w9WgXcQ", video_timestamp_sec=16)
    assert hv_1 == hv_2
    assert hv_1 != hv_3

    # Modern spoken safeguard prevents hsk=0 spoken neologisms from landing in Tier 4
    score_spoken, tier_spoken, _ = compute_priority("内耗", 0.0, 4.8, 0, 5, "spoken", 0)
    assert tier_spoken <= 3
    assert score_spoken >= 42.0


# ---------------------------------------------------------------------------
# 4. Phase 1 Migration Parity & Idempotency
# ---------------------------------------------------------------------------


def test_migrate_phase1_parity_and_idempotency(tmp_path: Path):
    target_db = tmp_path / "moci_migrated.sqlite3"
    res1 = migrate_phase1(target_db=target_db, verify_parity=True)
    assert res1["totalWords"] == 349
    assert res1["wordsInserted"] == 349
    assert res1["totalClusters"] == 18
    assert res1["clustersInserted"] == 18
    assert res1["contextsInserted"] == 349
    assert res1["cedictExactMatches"] == 347
    assert res1["srsStateCount"] == 0
    assert res1["maxScoreDiff"] <= 0.1
    assert res1["parityMismatches"] == []

    # Second run must be completely idempotent
    res2 = migrate_phase1(target_db=target_db, verify_parity=True)
    assert res2["wordsInserted"] == 0
    assert res2["clustersInserted"] == 0
    assert res2["contextsInserted"] == 0
    assert res2["totalWords"] == 349
    assert res2["srsStateCount"] == 0


# ---------------------------------------------------------------------------
# 5. API Endpoints: Health, Dataset ETag, SRS, Words & Contexts
# ---------------------------------------------------------------------------


def test_dataset_etag_and_export(isolated_env: Path):
    db_path = isolated_env / "moci.sqlite3"
    asyncio.run(_seed_sample_words(db_path))

    app = create_app()
    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["status"] == "ok"
        assert hdata["db"] == "ok"
        assert hdata["totalWords"] == 2
        assert hdata["cedictEntries"] > 100_000

        r1 = client.get("/api/dataset")
        assert r1.status_code == 200
        etag = r1.headers["etag"]
        assert etag.startswith('"v')
        body = r1.json()
        assert body["stats"]["totalWords"] == 2
        assert len(body["sources"]) >= 2
        xili = next(w for w in body["words"] if w["id"] == "犀利")
        assert xili["encounterCount"] == 2
        assert xili["sourceTypes"] == ["kobo", "text"]
        assert xili["enrichmentStatus"] == "ready"
        assert xili["book"] == "Book A"

        # 304 Not Modified on matching ETag
        r2 = client.get("/api/dataset", headers={"If-None-Match": etag})
        assert r2.status_code == 304
        assert r2.headers["etag"] == etag

        # Export endpoint
        exp = client.get("/api/export")
        assert exp.status_code == 200
        assert "attachment;" in exp.headers["content-disposition"]
        exp_json = exp.json()
        assert exp_json["dataset"]["stats"]["totalWords"] == 2
        assert exp_json["srs"] == {}


def test_srs_review_idempotency_undo_put_delete(isolated_env: Path):
    db_path = isolated_env / "moci.sqlite3"
    asyncio.run(_seed_sample_words(db_path))

    app = create_app()
    with TestClient(app) as client:
        # Initial SRS empty
        s0 = client.get("/api/srs")
        assert s0.status_code == 200
        assert s0.json()["cards"] == {}

        # First review with clientReviewId
        review_ts = now_ms()
        r1 = client.post(
            "/api/srs/review",
            json={
                "clientReviewId": "uuid-review-001",
                "wordId": "犀利",
                "rating": "good",
                "clientReviewedAt": review_ts,
                "surface": "kobo",
            },
        )
        assert r1.status_code == 200
        card1 = r1.json()["card"]
        log_id_1 = r1.json()["reviewLogId"]
        assert card1["status"] == "review"
        assert card1["reps"] == 1
        assert card1["stability"] == 1.5

        # Idempotent retry with same clientReviewId does NOT double-schedule
        r1_dup = client.post(
            "/api/srs/review",
            json={
                "clientReviewId": "uuid-review-001",
                "wordId": "犀利",
                "rating": "good",
                "clientReviewedAt": review_ts,
                "surface": "kobo",
            },
        )
        assert r1_dup.status_code == 200
        assert r1_dup.json()["reviewLogId"] == log_id_1
        assert r1_dup.json()["card"]["reps"] == 1
        assert r1_dup.json()["card"]["stability"] == 1.5

        # Second review advances reps to 2
        r2 = client.post(
            "/api/srs/review",
            json={
                "clientReviewId": "uuid-review-002",
                "wordId": "犀利",
                "rating": "easy",
                "surface": "desktop",
            },
        )
        assert r2.status_code == 200
        assert r2.json()["card"]["reps"] == 2

        # Undo second review -> restores exact card1 state
        u2 = client.post("/api/srs/undo", json={})
        assert u2.status_code == 200
        assert u2.json()["card"] == card1

        # Undo first review (card was new) -> restores None and deletes srs_state row
        u1 = client.post("/api/srs/undo", json={"reviewLogId": log_id_1})
        assert u1.status_code == 200
        assert u1.json()["card"] is None
        assert client.get("/api/srs").json()["cards"] == {}

        # PUT /api/srs merge mode skips unknown word IDs without 500 FK error
        put_res = client.put(
            "/api/srs",
            json={
                "mode": "merge",
                "cards": {
                    "犀利": {
                        "id": "犀利",
                        "status": "review",
                        "reps": 2,
                        "lapses": 0,
                        "stability": 4.5,
                        "difficulty": 4.8,
                        "intervalDays": 4.5,
                        "dueAt": review_ts + 100_000,
                        "lastReviewedAt": review_ts,
                    },
                    "不存在的词": {
                        "id": "不存在的词",
                        "status": "review",
                        "reps": 1,
                        "lapses": 0,
                        "stability": 1.5,
                        "difficulty": 5.0,
                        "intervalDays": 1.5,
                        "dueAt": review_ts + 100_000,
                        "lastReviewedAt": review_ts,
                    },
                },
            },
        )
        assert put_res.status_code == 200
        assert put_res.json()["imported"] == 1
        assert put_res.json()["skippedIds"] == ["不存在的词"]

        # Older lastReviewedAt does not overwrite newer state in merge mode
        put_older = client.put(
            "/api/srs",
            json={
                "mode": "merge",
                "cards": {
                    "犀利": {
                        "id": "犀利",
                        "status": "learning",
                        "reps": 1,
                        "lapses": 1,
                        "stability": 0.25,
                        "difficulty": 7.0,
                        "intervalDays": 0.007,
                        "dueAt": review_ts,
                        "lastReviewedAt": review_ts - 5000,
                    },
                },
            },
        )
        assert put_older.status_code == 200
        assert put_older.json()["imported"] == 0
        assert client.get("/api/srs").json()["cards"]["犀利"]["reps"] == 2

        # DELETE /api/srs/{word_id} resets card while keeping review_logs
        del_res = client.delete("/api/srs/犀利")
        assert del_res.status_code == 200
        assert del_res.json()["reset"] is True
        assert client.get("/api/srs").json()["cards"] == {}


def test_words_and_contexts_crud(isolated_env: Path):
    db_path = isolated_env / "moci.sqlite3"
    ctx_ids = asyncio.run(_seed_sample_words(db_path))

    app = create_app()
    with TestClient(app) as client:
        # Reject foreign primaryContextId
        bad_patch = client.patch(
            "/api/words/犀利",
            json={"primaryContextId": ctx_ids["fengli_1"]},
        )
        assert bad_patch.status_code == 400

        # Valid primaryContextId + pinyinOverride update
        ok_patch = client.patch(
            "/api/words/犀利",
            json={
                "primaryContextId": ctx_ids["xili_2"],
                "pinyinOverride": "xi1 li4",
                "usageNote": "Updated usage note",
            },
        )
        assert ok_patch.status_code == 200
        assert ok_patch.json()["word"]["pinyin"] == "xī lì"
        assert ok_patch.json()["word"]["primaryContextId"] == ctx_ids["xili_2"]

        # Create SRS record for 犀利, then delete its primary context -> promotes xili_1, keeps SRS!
        client.post("/api/srs/review", json={"wordId": "犀利", "rating": "good"})
        del_ctx = client.delete(f"/api/contexts/{ctx_ids['xili_2']}")
        assert del_ctx.status_code == 200
        assert del_ctx.json()["newPrimaryContextId"] == ctx_ids["xili_1"]
        assert "犀利" in client.get("/api/srs").json()["cards"]

        # Soft-archive 锋利 -> disappears from dataset & cluster contrastGuides filtered
        del_word = client.delete("/api/words/锋利")
        assert del_word.status_code == 200
        ds = client.get("/api/dataset").json()
        assert ds["stats"]["totalWords"] == 1
        # Contrast guide comparing [犀利, 锋利] now has only 1 active word -> filtered out
        assert ds["semanticClusters"][0]["contrastGuides"] == []


# ---------------------------------------------------------------------------
# 6. Auth, Kobo HTML Form Login, CSRF, Rate Limiting & CLI
# ---------------------------------------------------------------------------


def test_auth_kobo_form_csrf_bearer_and_rate_limit(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    db_path = isolated_env / "moci.sqlite3"
    asyncio.run(_seed_sample_words(db_path))

    pw_hash = hash_passphrase("super-secret-moci")
    assert verify_passphrase("super-secret-moci", pw_hash)
    assert not verify_passphrase("wrong", pw_hash)

    monkeypatch.setenv("MOCI_AUTH_ENABLED", "true")
    monkeypatch.setenv("MOCI_PASSPHRASE_HASH", pw_hash)
    monkeypatch.setenv("MOCI_API_TOKEN", "bootstrap-secret-token")
    monkeypatch.setenv("MOCI_TRUSTED_PROXY_HEADER", "CF-Connecting-IP")

    # Create DB API token via CLI and capture printed raw token
    assert cli_main(["create-token", "--label", "iOS Shortcut"]) == 0
    captured = capsys.readouterr().out
    raw_db_token = ""
    for line in captured.splitlines():
        if "Token (save now" in line:
            raw_db_token = line.split(":", 1)[1].strip()
    assert raw_db_token

    conn = open_sync_connection(db_path)
    try:
        tok_row = conn.execute("SELECT token_hash, label FROM auth_tokens WHERE kind = 'api_token'").fetchone()
        assert tok_row is not None
        assert tok_row["label"] == "iOS Shortcut"
        tok_hash_prefix = tok_row["token_hash"][:12]
    finally:
        conn.close()

    app = create_app()
    with TestClient(app) as client:
        # Unauthenticated requests fail 401; /api/auth/me and /api/health succeed
        assert client.get("/api/dataset").status_code == 401
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/auth/me").json() == {"authenticated": False, "authRequired": True}

        # Bootstrap Bearer token succeeds (and bypasses CSRF)
        bearer_headers = {"Authorization": "Bearer bootstrap-secret-token"}
        assert client.get("/api/dataset", headers=bearer_headers).status_code == 200
        assert client.post(
            "/api/srs/review",
            headers=bearer_headers,
            json={"wordId": "犀利", "rating": "good"},
        ).status_code == 200

        # DB-backed Bearer token from CLI works, then fails 401 after CLI revoke-token
        db_bearer = {"Authorization": f"Bearer {raw_db_token}"}
        assert client.get("/api/dataset", headers=db_bearer).status_code == 200
        assert cli_main(["revoke-token", tok_hash_prefix]) == 0
        assert client.get("/api/dataset", headers=db_bearer).status_code == 401

        # Kobo HTML form login with ?eink=1 redirect + Secure via X-Forwarded-Proto
        form_resp = client.post(
            "/api/auth/login",
            data={"passphrase": "super-secret-moci", "next": "/?eink=1"},
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Forwarded-Proto": "https",
            },
            follow_redirects=False,
        )
        assert form_resp.status_code == 303
        assert form_resp.headers["location"] == "/?eink=1"
        set_cookie_hdr = form_resp.headers["set-cookie"]
        assert "moci_session=" in set_cookie_hdr
        assert "httponly" in set_cookie_hdr.lower()
        assert "samesite=lax" in set_cookie_hdr.lower()
        assert "max-age=" in set_cookie_hdr.lower()
        assert "expires=" in set_cookie_hdr.lower()
        assert "secure" in set_cookie_hdr.lower()

        # Open redirect attempt sanitized to /
        open_redir = client.post(
            "/api/auth/login",
            data={"passphrase": "super-secret-moci", "next": "//evil.example/phish"},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )
        assert open_redir.status_code == 303
        assert open_redir.headers["location"] == "/"

        # Cookie works for GET /api/dataset
        assert client.get("/api/dataset").status_code == 200
        assert client.get("/api/auth/me").json() == {"authenticated": True, "authRequired": True}

        # CSRF check rejects cross-origin, missing-origin, or missing Content-Type/X-Requested-With
        csrf_missing = client.post("/api/srs/review", json={"wordId": "锋利", "rating": "good"})
        assert csrf_missing.status_code == 403
        csrf_evil = client.post(
            "/api/srs/review",
            headers={"Origin": "https://evil.example"},
            json={"wordId": "锋利", "rating": "good"},
        )
        assert csrf_evil.status_code == 403
        csrf_no_ct = client.post(
            "/api/auth/logout",
            headers={"Origin": "http://testserver"},
        )
        assert csrf_no_ct.status_code == 403

        # Same-origin JSON mutation succeeds
        csrf_ok = client.post(
            "/api/srs/review",
            headers={"Origin": "http://testserver"},
            json={"wordId": "锋利", "rating": "good"},
        )
        assert csrf_ok.status_code == 200

        # Logout with X-Requested-With: fetch revokes current session cookie
        lo = client.post(
            "/api/auth/logout",
            headers={"Origin": "http://testserver", "X-Requested-With": "fetch"},
        )
        assert lo.status_code == 200
        assert client.get("/api/dataset").status_code == 401

        # JSON login + logout-all revokes all browser sessions
        login_json = client.post("/api/auth/login", json={"passphrase": "super-secret-moci"})
        assert login_json.status_code == 200
        assert client.get("/api/dataset").status_code == 200
        lo_all = client.post(
            "/api/auth/logout-all",
            headers={"Origin": "http://testserver", "X-Requested-With": "fetch"},
        )
        assert lo_all.status_code == 200
        assert lo_all.json()["revokedAll"] is True
        assert client.get("/api/dataset").status_code == 401

        # Rate limit: 5 failed login attempts from same trusted-proxy IP -> 6th returns 429
        ip_hdr = {"CF-Connecting-IP": "203.0.113.42"}
        for _ in range(5):
            bad = client.post("/api/auth/login", headers=ip_hdr, json={"passphrase": "nope"})
            assert bad.status_code == 401
        locked = client.post("/api/auth/login", headers=ip_hdr, json={"passphrase": "super-secret-moci"})
        assert locked.status_code == 429


# ---------------------------------------------------------------------------
# 7. Online WAL-Safe Backup, Retention Pruning & Offsite Scrub/Encryption
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_online_backup_under_concurrent_writes_and_retention(isolated_env: Path):
    db_path = isolated_env / "moci.sqlite3"
    backups_dir = isolated_env / "backups"
    await _seed_sample_words(db_path)

    # Insert an auth token to verify offsite scrub removes it
    async with write_transaction(db_path) as conn:
        await conn.execute(
            "INSERT INTO auth_tokens (token_hash, kind, label, created_at) "
            "VALUES ('secret_hash_123', 'session_cookie', 'Test', ?)",
            (now_ms(),),
        )

    # Run backup concurrently with active writes (must never raise SQLITE_BUSY)
    async def writer_loop() -> None:
        for i in range(15):
            async with write_transaction(db_path) as wconn:
                await wconn.execute(
                    "INSERT OR REPLACE INTO app_meta (key, value) VALUES ('tick', ?)",
                    (str(i),),
                )
            await asyncio.sleep(0.005)

    backup_res, _ = await asyncio.gather(
        create_backup(db_path, backups_dir, snapshot_date=date(2026, 12, 28)),
        writer_loop(),
    )
    snap_path = Path(backup_res["path"])
    assert snap_path.exists()
    assert backup_res["sizeBytes"] > 0

    # Verify decompressed SQLite snapshot passes integrity_check
    raw_sqlite = gzip.decompress(snap_path.read_bytes())
    with tempfile.NamedTemporaryFile(suffix=".sqlite3") as tf:
        tf.write(raw_sqlite)
        tf.flush()
        c = sqlite3.connect(tf.name)
        try:
            assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert c.execute("SELECT COUNT(*) FROM words").fetchone()[0] == 2
        finally:
            c.close()

    # Retention test: create 40 daily snapshots -> retains exactly 7 daily + 4 weekly = 11 files
    pruning_dir = isolated_env / "prune_test"
    pruning_dir.mkdir()
    start = date(2026, 1, 1)
    for offset in range(40):
        d = start + timedelta(days=offset)
        (pruning_dir / f"moci-{d.isoformat()}.sqlite3.gz").write_bytes(b"stub")
    removed = prune_backups(pruning_dir, keep_daily=7, keep_weekly=4)
    remaining = list(pruning_dir.glob("moci-*.sqlite3.gz"))
    assert len(remaining) == 11
    assert len(removed) == 29

    # Offsite scrubbed & encrypted copy
    enc_path = create_offsite_backup_copy(
        db_path,
        isolated_env / "offsite.sqlite3.gz.enc",
        scrub_tokens=True,
        backup_key="my-backup-passphrase",
    )
    decrypted_gz = decrypt_offsite_backup(enc_path.read_bytes(), "my-backup-passphrase")
    decrypted_sqlite = gzip.decompress(decrypted_gz)
    with tempfile.NamedTemporaryFile(suffix=".sqlite3") as tf:
        tf.write(decrypted_sqlite)
        tf.flush()
        c = sqlite3.connect(tf.name)
        try:
            assert c.execute("SELECT COUNT(*) FROM auth_tokens").fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM words").fetchone()[0] == 2
        finally:
            c.close()
