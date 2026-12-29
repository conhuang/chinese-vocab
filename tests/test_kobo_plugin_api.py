"""Unit & integration tests for `POST /api/sync/kobo-words` and `GET /api/digest.epub`."""

from __future__ import annotations

import io
import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import httpx
import pytest
import pytest_asyncio

from backend.auth import hash_token, reset_rate_limiter
from backend.db import (
    get_dataset_version,
    get_read_conn,
    init_db,
    now_ms,
    write_transaction,
)
from backend.main import create_app
from backend.scoring import compute_provisional_word_fields, recompute_all_rankings
from backend.services import kobo_plugin_sync


@pytest_asyncio.fixture
async def env_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MOCI_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MOCI_ENV", "development")
    monkeypatch.setenv("MOCI_AUTH_ENABLED", "false")
    monkeypatch.setenv("MOCI_API_TOKEN", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    reset_rate_limiter()

    db_path = data_dir / "moci.sqlite3"
    await init_db(db_path)
    return db_path


async def _seed_api_token(db_path: Path, raw_token: str, label: str = "Kobo") -> None:
    ts = now_ms()
    async with write_transaction(db_path) as conn:
        await conn.execute(
            "INSERT INTO auth_tokens (token_hash, kind, label, created_at) "
            "VALUES (?, 'api_token', ?, ?)",
            (hash_token(raw_token), label, ts),
        )


async def _seed_session_cookie(db_path: Path, raw_cookie: str, label: str = "Browser") -> None:
    ts = now_ms()
    async with write_transaction(db_path) as conn:
        await conn.execute(
            "INSERT INTO auth_tokens (token_hash, kind, label, created_at, expires_at) "
            "VALUES (?, 'session_cookie', ?, ?, ?)",
            (hash_token(raw_cookie), label, ts, ts + 86_400_000),
        )


async def _seed_digest_deck(db_path: Path) -> None:
    """Seed two enriched semantic clusters with contrast guides, rich words, and SRS rows."""
    ts = now_ms()
    async with write_transaction(db_path) as conn:
        # Cluster 1: Visual clarity & observation (with Contrast Guides)
        guides_c1 = [
            {
                "words": ["透明", "清澈"],
                "note": "透明 (tòu míng) means transparent/see-through (literal or figurative like policy); 清澈 (qīng chè) describes crystal-clear water, skies, or eyes.",
            }
        ]
        await conn.execute(
            "INSERT INTO semantic_clusters "
            "(id, name, zh_name, summary, contrast_guides_json, word_count_at_guide_refresh, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 2, 1, ?, ?)",
            (
                "clarity-light",
                "Clarity & Transparency",
                "清晰与透明",
                "Words describing visual clarity, light, and openness.",
                json.dumps(guides_c1, ensure_ascii=False),
                ts,
                ts,
            ),
        )

        # Cluster 2: Strategy & Insight
        guides_c2 = [
            {
                "words": ["犀利", "锐利"],
                "note": "犀利 (xī lì) is used for sharp words, analysis, or gaze; 锐利 (ruì lì) emphasizes a physical blade or keen edge.",
            }
        ]
        await conn.execute(
            "INSERT INTO semantic_clusters "
            "(id, name, zh_name, summary, contrast_guides_json, word_count_at_guide_refresh, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?)",
            (
                "sharp-insight",
                "Sharpness & Insight",
                "犀利与洞察",
                "Expressive adjectives for sharp remarks, weapons, and keen perception.",
                json.dumps(guides_c2, ensure_ascii=False),
                ts,
                ts,
            ),
        )

        words_spec = [
            {
                "word": "透明",
                "seq": 1,
                "cluster_id": "clarity-light",
                "pos": "adjective",
                "hsk": 5,
                "usefulness": 5,
                "register": "general",
                "meaning": "transparent; open and aboveboard",
                "context_meaning": "Describes glass so clear that every detail outside is visible.",
                "usage_note": "Commonly pairs with 玻璃 (glass), 制度 (system), or 公开透明 (open and transparent).",
                "contrast_words": ["清澈"],
                "contrast_note": "Use 透明 for see-through materials or institutional openness; use 清澈 for water or eyes.",
                "book": "三体",
                "prev": "这面墙像玻璃一样",
                "next": "，连远处的星光都清晰可见。",
                "dict_override": {
                    "source": "CC-CEDICT",
                    "exactMatch": True,
                    "entries": [
                        {
                            "headword": "透明",
                            "traditional": None,
                            "pinyin": "tòu míng",
                            "definitions": ["transparent", "open (non-secretive)"],
                            "classifiers": [],
                        }
                    ],
                },
            },
            {
                "word": "清澈",
                "seq": 2,
                "cluster_id": "clarity-light",
                "pos": "adjective",
                "hsk": 6,
                "usefulness": 4,
                "register": "written",
                "meaning": "limpid; crystal clear",
                "context_meaning": "Refers to the clear mountain stream flowing past the village.",
                "usage_note": "Often appears in 清澈见底 (clear to the bottom).",
                "contrast_words": ["透明"],
                "contrast_note": "清澈 implies purity and freshness (water, sky), whereas 透明 focuses on light passing through.",
                "book": "边城",
                "prev": "河水十分",
                "next": "，游鱼历历可数。",
                "dict_override": {
                    "source": "CC-CEDICT",
                    "exactMatch": True,
                    "entries": [
                        {
                            "headword": "清澈",
                            "traditional": "清澈",
                            "pinyin": "qīng chè",
                            "definitions": ["limpid", "clear"],
                            "classifiers": ["条 (tiáo)"],
                        }
                    ],
                },
            },
            {
                "word": "犀利",
                "seq": 3,
                "cluster_id": "sharp-insight",
                "pos": "adjective",
                "hsk": 7,
                "usefulness": 4,
                "register": "written",
                "meaning": "incisive; sharp; trenchant",
                "context_meaning": "Highlights how piercing and direct the narrator's commentary was.",
                "usage_note": "Collocates with 眼神 (gaze), 言辞 (remarks), and 批评 (criticism).",
                "contrast_words": [],
                "contrast_note": "Stronger and more figurative than 尖锐 for commentary or wit.",
                "book": "活着",
                "prev": "她的评论一贯",
                "next": "，直指要害。",
                "dict_override": {
                    "source": "CC-CEDICT",
                    "exactMatch": True,
                    "entries": [
                        {
                            "headword": "犀利",
                            "traditional": "犀利",
                            "pinyin": "xī lì",
                            "definitions": ["sharp", "incisive", "trenchant"],
                            "classifiers": ["把 (bǎ)"],
                        }
                    ],
                },
            },
            {
                "word": "飞机",
                "seq": 4,
                "cluster_id": "clarity-light",
                "pos": "noun",
                "hsk": 2,
                "usefulness": 5,
                "register": "spoken",
                "meaning": "airplane",
                "context_meaning": "The aircraft soaring across the clear blue sky.",
                "usage_note": "Takes classifier 架 (jià): 一架飞机.",
                "contrast_words": [],
                "contrast_note": "",
                "book": "现代故事",
                "prev": "一架银色的",
                "next": "掠过云层。",
                "dict_override": None,
            },
        ]

        for spec in words_spec:
            w = spec["word"]
            prov = compute_provisional_word_fields(w)
            dict_json = (
                json.dumps(spec["dict_override"], ensure_ascii=False)
                if spec["dict_override"] is not None
                else prov["dictionary_json"]
            )
            await conn.execute(
                "INSERT INTO words "
                "(id, word, seq, pinyin, syllables_json, pos, meaning, context_meaning, "
                " usage_note, hsk, usefulness, register, zipf, char_zipf, priority_score, "
                " priority_tier, score_breakdown_json, cluster_id, contrast_words_json, "
                " contrast_note, dictionary_json, enrichment_status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)",
                (
                    w,
                    w,
                    spec["seq"],
                    prov["pinyin"],
                    prov["syllables_json"],
                    spec["pos"],
                    spec["meaning"],
                    spec["context_meaning"],
                    spec["usage_note"],
                    spec["hsk"],
                    spec["usefulness"],
                    spec["register"],
                    prov["zipf"],
                    prov["char_zipf"],
                    prov["priority_score"],
                    prov["priority_tier"],
                    prov["score_breakdown_json"],
                    spec["cluster_id"],
                    json.dumps(spec["contrast_words"], ensure_ascii=False),
                    spec["contrast_note"],
                    dict_json,
                    ts,
                    ts,
                ),
            )
            full_ctx = f'{spec["prev"]}{w}{spec["next"]}'
            cur = await conn.execute(
                "INSERT INTO word_contexts "
                "(word_id, source_type, source_title, prev_context, matched_text, next_context, "
                " full_context, dedup_hash, captured_at) "
                "VALUES (?, 'kobo', ?, ?, ?, ?, ?, ?, ?)",
                (
                    w,
                    spec["book"],
                    spec["prev"],
                    w,
                    spec["next"],
                    full_ctx,
                    f"digest-hash-{w}",
                    ts,
                ),
            )
            await conn.execute(
                "UPDATE words SET primary_context_id = ? WHERE id = ?",
                (int(cur.lastrowid), w),
            )

        await recompute_all_rankings(conn)

        # Make 犀利 due now; leave 透明 & 清澈 & 飞机 unseen or future
        await conn.execute(
            "INSERT INTO srs_state "
            "(word_id, status, reps, lapses, stability, difficulty, interval_days, "
            " due_at, last_reviewed_at, updated_at) "
            "VALUES ('犀利', 'review', 3, 0, 5.0, 5.0, 5.0, ?, ?, ?)",
            (ts - 60_000, ts - 86_400_000, ts - 86_400_000),
        )


# =============================================================================
# 1. POST /api/sync/kobo-words Tests
# =============================================================================


@pytest.mark.asyncio
async def test_kobo_words_import_normalization_dedup_archived_and_srs_preservation(
    env_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    enqueued = {"count": 0}
    monkeypatch.setattr(
        kobo_plugin_sync,
        "enqueue_enrichment",
        lambda: enqueued.__setitem__("count", enqueued["count"] + 1),
    )

    ts = now_ms()
    # Pre-seed an archived word ("归档") and an active word ("透明") with existing srs_state
    async with write_transaction(env_db) as conn:
        for wid, archived in (("归档", 1), ("透明", 0)):
            prov = compute_provisional_word_fields(wid)
            await conn.execute(
                "INSERT INTO words "
                "(id, word, seq, pinyin, syllables_json, zipf, char_zipf, "
                " priority_score, priority_tier, score_breakdown_json, dictionary_json, "
                " enrichment_status, archived, created_at, updated_at) "
                "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?)",
                (
                    wid,
                    wid,
                    prov["pinyin"],
                    prov["syllables_json"],
                    prov["zipf"],
                    prov["char_zipf"],
                    prov["priority_score"],
                    prov["priority_tier"],
                    prov["score_breakdown_json"],
                    prov["dictionary_json"],
                    archived,
                    ts,
                    ts,
                ),
            )
        await conn.execute(
            "INSERT INTO srs_state "
            "(word_id, status, reps, lapses, stability, difficulty, interval_days, "
            " due_at, last_reviewed_at, updated_at) "
            "VALUES ('透明', 'review', 4, 1, 12.5, 4.8, 12.5, ?, ?, ?)",
            (ts + 500_000, ts - 100_000, ts - 100_000),
        )

    async with get_read_conn(env_db) as conn:
        v_before = await get_dataset_version(conn)

    payload = {
        "words": [
            {
                # Traditional Chinese headword & context -> normalized via OpenCC tw2s to 透过
                "word": "透過",
                "book": "三體",
                "prevContext": "光線從玻璃",
                "nextContext": "進來。",
                "createTime": 1710000000,
                "reviewTime": 1710086400,
                "dueTime": 1710172800,
                "reviewCount": 3,
                "streakCount": 2,
            },
            {
                # Existing active word with existing SRS state
                "word": "透明",
                "book": "科学读本",
                "prevContext": "这层薄膜十分",
                "nextContext": "。",
                "createTime": 1710000500,
                "reviewCount": 9,
                "streakCount": 5,
            },
            {
                # Archived word -> must be skipped and NOT resurrected
                "word": "歸檔",
                "book": "档案学",
                "prevContext": "文件已经",
                "nextContext": "。",
                "createTime": 1710000600,
            },
            {
                # Non-CJK & empty words -> skipped cleanly without error
                "word": "ephemeral",
                "book": "English Novel",
                "prevContext": "so ",
                "nextContext": " indeed",
            },
            {
                "word": "   ",
                "book": "Empty",
            },
        ]
    }

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post("/api/sync/kobo-words", json=payload)
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["status"] == "success"
        assert d1["runId"] >= 1
        assert d1["wordsAdded"] == 1  # 透过
        assert d1["contextsAdded"] == 2  # 透过 + new context for 透明
        assert d1["skippedArchived"] == 1  # 归档
        assert d1["totalReceived"] == 5
        assert d1["pendingEnrichment"] == 1
        assert enqueued["count"] == 1

        # Second identical push -> 100% idempotent (0 words added, 0 contexts added)
        r2 = await client.post("/api/sync/kobo-words", json=payload)
        assert r2.status_code == 200, r2.text
        d2 = r2.json()
        assert d2["status"] == "success"
        assert d2["runId"] > d1["runId"]
        assert d2["wordsAdded"] == 0
        assert d2["contextsAdded"] == 0
        assert d2["skippedArchived"] == 1
        assert d2["totalReceived"] == 5
        assert d2["pendingEnrichment"] == 1
        assert enqueued["count"] == 1  # not re-enqueued when 0 words added

    async with get_read_conn(env_db) as conn:
        v_after = await get_dataset_version(conn)
        assert v_after == v_before + 1

        # Verify OpenCC tw2s normalization & provisional scoring for 透过
        w_cur = await conn.execute("SELECT * FROM words WHERE id = '透过'")
        w_row = await w_cur.fetchone()
        assert w_row is not None
        assert w_row["enrichment_status"] == "pending"
        assert w_row["pinyin"] != ""
        assert float(w_row["priority_score"]) > 0
        assert int(w_row["priority_rank"]) >= 1
        dict_obj = json.loads(w_row["dictionary_json"])
        assert dict_obj["source"] == "CC-CEDICT"

        ctx_cur = await conn.execute(
            "SELECT * FROM word_contexts WHERE word_id = '透过'"
        )
        ctx_row = await ctx_cur.fetchone()
        assert ctx_row is not None
        assert ctx_row["source_type"] == "kobo"
        assert ctx_row["matched_text"] == "透過"
        assert ctx_row["full_context"] == "光线从玻璃透过进来。"
        assert int(ctx_row["koreader_review_count"]) == 3
        assert int(ctx_row["koreader_streak_count"]) == 2

        # Archived word remained archived and gained 0 contexts
        arch_cur = await conn.execute("SELECT archived FROM words WHERE id = '归档'")
        arch_row = await arch_cur.fetchone()
        assert arch_row is not None and int(arch_row["archived"]) == 1
        arch_ctx = await (
            await conn.execute("SELECT COUNT(*) AS cnt FROM word_contexts WHERE word_id = '归档'")
        ).fetchone()
        assert int(arch_ctx["cnt"]) == 0

        # srs_state was NEVER touched or created for newly imported words
        srs_rows = await (await conn.execute("SELECT * FROM srs_state")).fetchall()
        assert len(srs_rows) == 1
        assert srs_rows[0]["word_id"] == "透明"
        assert int(srs_rows[0]["reps"]) == 4
        assert float(srs_rows[0]["stability"]) == pytest.approx(12.5)

        # sync_runs audit rows logged with source = 'kobo_plugin'
        runs = await (
            await conn.execute(
                "SELECT * FROM sync_runs WHERE source = 'kobo_plugin' ORDER BY id ASC"
            )
        ).fetchall()
        assert len(runs) == 2
        assert runs[0]["status"] == "success"
        assert int(runs[0]["words_added"]) == 1
        assert int(runs[0]["contexts_added"]) == 2
        assert runs[1]["status"] == "success"
        assert int(runs[1]["words_added"]) == 0
        assert int(runs[1]["contexts_added"]) == 0


@pytest.mark.asyncio
async def test_kobo_words_bearer_auth_csrf_and_payload_limit(
    env_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOCI_AUTH_ENABLED", "true")
    raw_token = "kobo-plugin-bearer-secret-token-123"
    raw_cookie = "browser-session-cookie-secret-456"
    await _seed_api_token(env_db, raw_token, label="Kobo Clara")
    await _seed_session_cookie(env_db, raw_cookie, label="Safari")
    monkeypatch.setattr(kobo_plugin_sync, "enqueue_enrichment", lambda: None)

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    body = {"words": [{"word": "清晰", "book": "读本", "prevContext": "思路", "nextContext": "。"}]}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Unauthenticated -> 401
        r_unauth = await client.post("/api/sync/kobo-words", json=body)
        assert r_unauth.status_code == 401

        # 2. Cookie auth WITHOUT Origin/Referer -> 403 CSRF_FAILED
        r_csrf_fail = await client.post(
            "/api/sync/kobo-words",
            json=body,
            headers={"Cookie": f"moci_session={raw_cookie}"},
        )
        assert r_csrf_fail.status_code == 403

        # 3. Bearer token auth (no Origin/Referer needed, as from KOReader Lua) -> 200
        r_bearer = await client.post(
            "/api/sync/kobo-words",
            json=body,
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert r_bearer.status_code == 200, r_bearer.text
        assert r_bearer.json()["wordsAdded"] == 1

        # 4. Payload exceeding 5000 items -> 422 validation error
        too_many = {"words": [{"word": "清晰"}] * 5001}
        r_limit = await client.post(
            "/api/sync/kobo-words",
            json=too_many,
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert r_limit.status_code == 422

    # Service-level validation also rejects > 5000 items directly
    with pytest.raises(kobo_plugin_sync.KoboPluginSyncValidationError):
        await kobo_plugin_sync.import_kobo_plugin_words(
            [{"word": "清晰"}] * 5001, db_path=env_db
        )


# =============================================================================
# 2. GET /api/digest.epub Tests
# =============================================================================


@pytest.mark.asyncio
async def test_digest_epub_structure_xml_and_content(
    env_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed_digest_deck(env_db)
    monkeypatch.setenv("MOCI_AUTH_ENABLED", "true")
    raw_token = "kobo-digest-token-789"
    await _seed_api_token(env_db, raw_token, label="Kobo")

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    today_iso = datetime.now(timezone.utc).date().isoformat()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated -> 401
        r_unauth = await client.get("/api/digest.epub")
        assert r_unauth.status_code == 401

        # Authenticated with Bearer token -> 200 EPUB
        resp = await client.get(
            "/api/digest.epub?scope=due_and_next&limit=25",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/epub+zip")
        assert f'filename="moci-digest-{today_iso}.epub"' in resp.headers["content-disposition"]

        epub_bytes = resp.content
        assert len(epub_bytes) > 500

        with zipfile.ZipFile(io.BytesIO(epub_bytes), "r") as zf:
            infos = zf.infolist()
            names = [info.filename for info in infos]

            # EPUB 3 spec: mimetype MUST be first entry and stored uncompressed
            assert infos[0].filename == "mimetype"
            assert infos[0].compress_type == zipfile.ZIP_STORED
            assert zf.read("mimetype") == b"application/epub+zip"

            # Core EPUB files present
            assert "META-INF/container.xml" in names
            assert "OEBPS/content.opf" in names
            assert "OEBPS/nav.xhtml" in names
            assert "OEBPS/toc.ncx" in names
            assert "OEBPS/styles.css" in names
            assert "OEBPS/title.xhtml" in names

            chapter_names = [n for n in names if n.startswith("OEBPS/chapter-") and n.endswith(".xhtml")]
            assert len(chapter_names) == 2  # clarity-light & sharp-insight

            # Every XML / XHTML / OPF / NCX document MUST be well-formed XML
            xml_files = [
                n for n in names if n.endswith((".xml", ".xhtml", ".opf", ".ncx"))
            ]
            parsed_texts: dict[str, str] = {}
            for xml_name in xml_files:
                raw_xml = zf.read(xml_name).decode("utf-8")
                ET.fromstring(raw_xml)  # raises ParseError if malformed
                parsed_texts[xml_name] = raw_xml

            # Verify title page & navigation
            title_xml = parsed_texts["OEBPS/title.xhtml"]
            assert f"墨词 MoCi Study Digest — {today_iso}" in title_xml
            nav_xml = parsed_texts["OEBPS/nav.xhtml"]
            assert "清晰与透明" in nav_xml
            assert "犀利与洞察" in nav_xml

            # Combine chapter XHTML and verify rich content
            chapters_combined = "\n".join(parsed_texts[c] for c in chapter_names)

            # Real words
            for expected_word in ("透明", "清澈", "犀利", "飞机"):
                assert expected_word in chapters_combined

            # Tone-marked pinyin + superscript tone numbers
            assert "tòu" in chapters_combined
            assert '<sup class="tone-num">4</sup>' in chapters_combined

            # Bolded target word in Kobo book sentence
            assert '<strong class="target-word">透明</strong>' in chapters_combined
            assert "三体" in chapters_combined

            # LLM Contextual Explanation + Usage & Collocation
            assert "Describes glass so clear that every detail outside is visible." in chapters_combined
            assert "Usage &amp; Collocation" in chapters_combined
            assert "公开透明" in chapters_combined

            # CC-CEDICT glosses with Traditional form (飛機 for 飞机) & measure words (CL)
            assert "CC-CEDICT Dictionary" in chapters_combined
            assert "飛機" in chapters_combined
            assert "Measure words (CL):" in chapters_combined

            # Near-Synonym Contrast note & cluster Contrast Guides
            assert "Near-Synonym Contrast" in chapters_combined
            assert "Contrast Guides" in chapters_combined
            assert "透明 vs 清澈" in chapters_combined
            assert "crystal-clear water, skies, or eyes" in chapters_combined


@pytest.mark.asyncio
async def test_digest_epub_scope_and_filter_params(env_db: Path) -> None:
    await _seed_digest_deck(env_db)
    app = create_app()
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # scope=due should include ONLY the due word (犀利)
        r_due = await client.get("/api/digest.epub?scope=due&limit=25")
        assert r_due.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_due.content), "r") as zf:
            ch_files = [n for n in zf.namelist() if n.startswith("OEBPS/chapter-")]
            assert len(ch_files) == 1
            ch_xml = zf.read(ch_files[0]).decode("utf-8")
            ET.fromstring(ch_xml)
            assert "犀利" in ch_xml
            assert "透明" not in ch_xml

        # clusterId filter should restrict to that cluster
        r_cluster = await client.get("/api/digest.epub?clusterId=clarity-light&limit=25")
        assert r_cluster.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_cluster.content), "r") as zf:
            ch_files = [n for n in zf.namelist() if n.startswith("OEBPS/chapter-")]
            assert len(ch_files) == 1
            ch_xml = zf.read(ch_files[0]).decode("utf-8")
            ET.fromstring(ch_xml)
            assert "透明" in ch_xml
            assert "犀利" not in ch_xml

        # limit=1 in due_and_next should pick the 1 due word first (犀利)
        r_lim = await client.get("/api/digest.epub?scope=due_and_next&limit=1")
        assert r_lim.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_lim.content), "r") as zf:
            ch_files = [n for n in zf.namelist() if n.startswith("OEBPS/chapter-")]
            assert len(ch_files) == 1
            ch_xml = zf.read(ch_files[0]).decode("utf-8")
            ET.fromstring(ch_xml)
            assert "犀利" in ch_xml
            assert "透明" not in ch_xml

        # tier filter should restrict words cleanly and always return valid XML
        r_tier = await client.get("/api/digest.epub?tier=1&limit=25")
        assert r_tier.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_tier.content), "r") as zf:
            for name in zf.namelist():
                if name.endswith((".xml", ".xhtml", ".opf", ".ncx")):
                    ET.fromstring(zf.read(name).decode("utf-8"))
