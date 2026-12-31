"""Comprehensive unit & integration tests for MoCi Phase 3 (Mobile & Desktop Text Capture).

Covers every Phase 3 backend requirement and acceptance criterion:
- Boilerplate stripping (WeChat Read, Kindle, Zhihu, Traditional wrappers, 《书名》 extraction)
- Candidate extraction & learner-value ranking (unseen first, lower Zipf / multi-char compounds first,
  stop-word filtering, cap at 10, Traditional->Simplified normalization)
- Direct word capture (<=6 CJK), provisional scoring, notificationText, dataset_version bump
- Traditional -> Simplified merge (`鋒利` -> `锋利`), unmodified `matched_text`, multi-context append
  preserving `srs_state` untouched, `dedup_hash` idempotency with tracking-param stripping
- `archived = 1` resurrection on user-initiated capture
- Strict `sourceUrl` validation rejecting `javascript:`, `data:`, `file:` (never fetches URL)
- Per-context polyphone & sense enrichment via mocked Gemini (`地道` dìdao vs dìdào, `行` xíng/háng),
  verifying `GET /api/dataset` exposes encounter-specific `pinyin`, `syllables`, `contextMeaning`
- `waitForEnrichment=True` inline completion and graceful timeout fallback
- `PATCH /api/contexts/{id}` (sourceTitle, fullContext auto-split, contextMeaning, pinyinOverride,
  invalid sourceUrl rejection) & `DELETE /api/contexts/{id}` (atomic primary promotion, preserving word
  and `srs_state`, bumping `dataset_version`)
- Bearer token & Cookie+CSRF auth enforcement + 60 req/min rate limit on `POST /api/capture/text`
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient

from backend.auth import ApiError, hash_passphrase, hash_token, reset_rate_limiter
from backend.db import (
    get_dataset_version,
    get_read_conn,
    init_db,
    now_ms,
    write_transaction,
)
from backend.main import create_app
from backend.scoring import (
    build_dataset_payload,
    compute_priority,
    compute_word_zipf,
    get_pinyin_data,
    lookup_dictionary,
    recompute_all_rankings,
)
from backend.services import enrichment, text_capture
from backend.services.text_capture import (
    capture_text_word,
    extract_text_candidates,
    strip_quote_boilerplate,
    validate_source_url,
)


def _gemini_ok_response(payload_obj: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": json.dumps(payload_obj, ensure_ascii=False)}
                        ]
                    }
                }
            ]
        },
    )


@pytest_asyncio.fixture
async def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MOCI_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MOCI_ENV", "development")
    monkeypatch.setenv("MOCI_AUTH_ENABLED", "false")
    monkeypatch.delenv("MOCI_PASSPHRASE_HASH", raising=False)
    monkeypatch.delenv("MOCI_API_TOKEN", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(enrichment, "GEMINI_RETRY_DELAY_BASE_SECONDS", 0.0)
    reset_rate_limiter()

    db_path = data_dir / "moci.sqlite3"
    await init_db(db_path)
    return db_path


async def _seed_enriched_words(db_path: Path) -> dict[str, int]:
    """Seed ready words ('犀利', '锋利', '地道') with contexts and SRS state for tests."""
    ts = now_ms()
    ctx_ids: dict[str, int] = {}
    async with write_transaction(db_path) as conn:
        await conn.execute(
            "INSERT INTO semantic_clusters "
            "(id, name, zh_name, summary, contrast_guides_json, is_active, created_at, updated_at) "
            "VALUES ('clarity-sharpness', 'Sharpness', '锋利与澄澈', 'Sharpness', '[]', 1, ?, ?)",
            (ts, ts),
        )
        words_spec = [
            (1, "犀利", "xī lì", None, "adj.", "sharp; incisive", "piercing gaze", "kobo", "时光尽头", "他的眼神十分", "。", "他的眼神十分犀利。"),
            (2, "锋利", "fēng lì", None, "adj.", "sharp (blade)", "razor-sharp blade", "kobo", "时光尽头", "刀刃非常", "。", "刀刃非常锋利。"),
            (3, "地道", "dì dào", "di4 dao4", "n.", "underground tunnel", "dug an underground tunnel", "kobo", "抗战史", "他们挖了一条", "。", "他们挖了一条地道。"),
        ]
        for seq, wid, py_display, py_ov, pos, meaning, ctx_m, st, title, prev_c, next_c, full_c in words_spec:
            py_data = get_pinyin_data(wid, py_ov)
            z, cz = compute_word_zipf(wid)
            d = lookup_dictionary(wid, py_data["pinyin"])
            await conn.execute(
                "INSERT INTO words "
                "(id, word, seq, pinyin, syllables_json, pinyin_override, pos, meaning, context_meaning, "
                " usage_note, hsk, usefulness, register, zipf, char_zipf, cluster_id, dictionary_json, "
                " enrichment_status, archived, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'note', 6, 4, 'general', ?, ?, 'clarity-sharpness', ?, 'ready', 0, ?, ?)",
                (
                    wid,
                    wid,
                    seq,
                    py_data["pinyin"],
                    json.dumps(py_data["syllables"], ensure_ascii=False),
                    py_ov,
                    pos,
                    meaning,
                    ctx_m,
                    z,
                    cz,
                    json.dumps(d, ensure_ascii=False),
                    ts - 5000,
                    ts - 5000,
                ),
            )
            cur = await conn.execute(
                "INSERT INTO word_contexts "
                "(word_id, source_type, source_title, prev_context, matched_text, next_context, "
                " full_context, context_meaning, context_enrichment_status, dedup_hash, captured_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)",
                (wid, st, title, prev_c, wid, next_c, full_c, ctx_m, f"seed-{wid}", ts - 5000),
            )
            cid = int(cur.lastrowid)
            ctx_ids[wid] = cid
            await conn.execute(
                "UPDATE words SET primary_context_id = ? WHERE id = ?",
                (cid, wid),
            )
        await recompute_all_rankings(conn)
    return ctx_ids


# ---------------------------------------------------------------------------
# 1. Boilerplate Stripping & URL Validation
# ---------------------------------------------------------------------------


def test_strip_quote_boilerplate_variants():
    # WeChat Read quote + 《书名》 + outer 「」
    cleaned, title = strip_quote_boilerplate(
        "「他那双犀利的眼睛让人不寒而栗。」——摘自《三体》来自微信读书"
    )
    assert cleaned == "他那双犀利的眼睛让人不寒而栗。"
    assert title == "三体"

    # Multiline WeChat Read with spaced dash and author parenthetical
    cleaned2, title2 = strip_quote_boilerplate(
        "◆ 2026/01/02 发表想法\n“在黑暗森林里，每个文明都是带枪的猎人。”\n—— 摘自《三体Ⅱ·黑暗森林》（刘慈欣）\n分享自微信读书"
    )
    assert cleaned2 == "在黑暗森林里，每个文明都是带枪的猎人。"
    assert title2 == "三体Ⅱ·黑暗森林"

    # Traditional Chinese share footer
    cleaned3, title3 = strip_quote_boilerplate(
        "「這把刀非常鋒利。」——摘自《古龍全集》來自微信讀書"
    )
    assert cleaned3 == "這把刀非常鋒利。"
    assert title3 == "古龍全集"

    # Kindle share footer
    cleaned4, title4 = strip_quote_boilerplate(
        "精神内耗让人疲惫不堪。\n从您的 Kindle 分享"
    )
    assert cleaned4 == "精神内耗让人疲惫不堪。"
    assert title4 is None

    # Normal sentence containing a book title mid-sentence must NOT be stripped
    cleaned5, title5 = strip_quote_boilerplate("我在读《三体》，觉得非常震撼。")
    assert cleaned5 == "我在读《三体》，觉得非常震撼。"
    assert title5 is None


def test_validate_source_url_strict():
    assert validate_source_url(None) is None
    assert validate_source_url("   ") is None
    assert validate_source_url("https://www.bbc.com/zhongwen/simp/123") == "https://www.bbc.com/zhongwen/simp/123"
    assert validate_source_url("http://example.com/a?x=1") == "http://example.com/a?x=1"

    for bad in [
        "javascript:alert(1)",
        "JAVASCRIPT:void(0)",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "http:///no-host",
        "not a url",
    ]:
        with pytest.raises(ApiError) as exc_info:
            validate_source_url(bad)
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["error"]["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# 2. Candidate Extraction & Learner-Value Ranking
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_extract_text_candidates_ranking_and_boilerplate(isolated_db: Path):
    await _seed_enriched_words(isolated_db)

    raw_quote = "「他那双犀利的眼睛让人不寒而栗。」——摘自《三体》来自微信读书"
    async with get_read_conn(isolated_db) as conn:
        result = await extract_text_candidates(conn, raw_quote)

    assert result["needsWordSelection"] is True
    assert result["cleanedContext"] == "他那双犀利的眼睛让人不寒而栗。"
    assert result["extractedTitle"] == "三体"

    cands = result["candidates"]
    words = [c["word"] for c in cands]
    assert "不寒而栗" in words
    assert "犀利" in words
    # Single-char & stop words must be filtered out
    assert "他" not in words
    assert "的" not in words
    assert "眼睛" not in words

    # Unseen lower-Zipf idiom `不寒而栗` must rank BEFORE in-deck `犀利`
    assert words.index("不寒而栗") < words.index("犀利")
    cand_map = {c["word"]: c for c in cands}
    assert cand_map["不寒而栗"]["inDeck"] is False
    assert cand_map["犀利"]["inDeck"] is True
    assert cand_map["不寒而栗"]["pinyin"]
    assert cand_map["不寒而栗"]["gloss"]
    assert isinstance(cand_map["不寒而栗"]["zipf"], float)


@pytest.mark.asyncio
async def test_extract_text_candidates_caps_at_10_and_normalizes_traditional(isolated_db: Path):
    long_trad_sentence = (
        "這篇文章剖析了官僚主義、形式主義、急功近利、弄虛作假、敷衍塞責、"
        "推諉扯皮、因循守舊、墨守成規、好大喜功、剛愎自用、沽名釣譽、爾虞我詐等現象。"
    )
    async with get_read_conn(isolated_db) as conn:
        result = await extract_text_candidates(conn, long_trad_sentence, max_candidates=10)

    assert result["needsWordSelection"] is True
    assert len(result["candidates"]) <= 10
    assert result["choiceLabels"][-1] == "Type custom word…"
    assert len(result["choiceLabels"]) == len(result["candidates"]) + 1
    # Must be Simplified-normalized
    assert "官僚主义" in result["cleanedContext"]
    for c in result["candidates"]:
        assert len(c["word"]) >= 2


@pytest.mark.asyncio
async def test_capture_omitted_word_with_short_context_saves_directly(isolated_db: Path):
    """Omitting `word` with 1..6 CJK chars in `context` (Apple Shortcut fast path) saves directly."""
    status, payload = await capture_text_word(
        word=None,
        context="内耗",
        source_title="Apple Shortcut",
        db_path=isolated_db,
    )
    assert status == 201
    assert payload["created"] is True
    assert payload["word"]["id"] == "内耗"
    assert "内耗" in payload["notificationText"]


# ---------------------------------------------------------------------------
# 3. Capture Flow: Direct Word, Traditional Merge, Multi-Context, Dedup, Un-Archive
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capture_direct_word_traditional_merge_and_srs_preservation(isolated_db: Path):
    await _seed_enriched_words(isolated_db)

    # Record SRS progress on `锋利` before capturing Traditional `鋒利`
    ts = now_ms()
    async with write_transaction(isolated_db) as conn:
        await conn.execute(
            "INSERT INTO srs_state "
            "(word_id, status, reps, lapses, stability, difficulty, interval_days, due_at, last_reviewed_at, updated_at) "
            "VALUES ('锋利', 'review', 3, 0, 12.5, 4.8, 12.5, ?, ?, ?)",
            (ts + 86400_000, ts - 1000, ts - 1000),
        )
        ver_before = await get_dataset_version(conn)

    # 1. Capture new short word `内耗`
    status1, body1 = await capture_text_word(
        word="内耗",
        context="别再精神内耗了。",
        source_type="text",
        source_title="小红书笔记",
        db_path=isolated_db,
    )
    assert status1 == 201
    assert body1["created"] is True
    assert body1["duplicateContext"] is False
    assert body1["word"]["id"] == "内耗"
    assert body1["word"]["enrichmentStatus"] == "pending"
    assert body1["word"]["encounterCount"] == 1
    assert "Saved 内耗" in body1["notificationText"]
    assert body1["word"]["pinyin"]

    # 2. Capture Traditional `鋒利` -> merges into Simplified `锋利`!
    status2, body2 = await capture_text_word(
        word="鋒利",
        context="這把刀非常鋒利，切菜很順手。",
        source_type="text",
        source_title="Test Article",
        source_url="https://example.com/article?id=7&utm_source=wechat&fbclid=xyz#top",
        db_path=isolated_db,
    )
    assert status2 == 201
    assert body2["created"] is True
    assert body2["duplicateContext"] is False
    assert body2["word"]["id"] == "锋利"
    assert body2["word"]["encounterCount"] == 2
    assert "[2×]" in body2["notificationText"]
    new_ctx_id = body2["contextId"]

    # 3. Duplicate submission without tracking params -> idempotent 200 OK!
    status_dup, body_dup = await capture_text_word(
        word="锋利",
        context="这把刀非常锋利，切菜很顺手。",
        source_type="text",
        source_title="Different Title Ignored When Canonical URL Matches",
        source_url="https://example.com/article?id=7",
        db_path=isolated_db,
    )
    assert status_dup == 200
    assert body_dup["created"] is False
    assert body_dup["duplicateContext"] is True
    assert body_dup["contextId"] == new_ctx_id
    assert body_dup["word"]["encounterCount"] == 2

    # Verify DB invariants: no duplicate `words`, SRS untouched, `matched_text` == '鋒利',
    # `context_enrichment_status` == 'pending' for existing ready word, dataset_version bumped
    async with get_read_conn(isolated_db) as conn:
        ver_after = await get_dataset_version(conn)
        assert ver_after > ver_before

        w_cnt = (await (await conn.execute("SELECT COUNT(*) FROM words WHERE id IN ('锋利', '鋒利')")).fetchone())[0]
        assert w_cnt == 1

        srs = await (await conn.execute("SELECT reps, stability, status FROM srs_state WHERE word_id = '锋利'")).fetchone()
        assert srs["reps"] == 3
        assert srs["stability"] == 12.5
        assert srs["status"] == "review"

        ctx = await (await conn.execute("SELECT * FROM word_contexts WHERE id = ?", (new_ctx_id,))).fetchone()
        assert ctx["matched_text"] == "鋒利"
        assert ctx["full_context"] == "这把刀非常锋利，切菜很顺手。"
        assert ctx["prev_context"] == "这把刀非常"
        assert ctx["next_context"] == "，切菜很顺手。"
        assert ctx["context_enrichment_status"] == "pending"


@pytest.mark.asyncio
async def test_capture_unarchives_archived_word(isolated_db: Path):
    await _seed_enriched_words(isolated_db)

    async with write_transaction(isolated_db) as conn:
        await conn.execute("UPDATE words SET archived = 1 WHERE id = '犀利'")

    status, body = await capture_text_word(
        word="犀利",
        context="这篇评论写得非常犀利。",
        source_type="manual",
        db_path=isolated_db,
    )
    assert status == 201
    assert body["created"] is True
    assert body["word"]["encounterCount"] == 2

    async with get_read_conn(isolated_db) as conn:
        row = await (await conn.execute("SELECT archived FROM words WHERE id = '犀利'")).fetchone()
        assert int(row["archived"]) == 0


@pytest.mark.asyncio
async def test_capture_omitted_word_with_long_context_auto_extracts(isolated_db: Path):
    await _seed_enriched_words(isolated_db)

    status, body = await capture_text_word(
        word=None,
        context="「他那双犀利的眼睛让人不寒而栗。」——摘自《三体》来自微信读书",
        db_path=isolated_db,
    )
    assert status == 200
    assert body["needsWordSelection"] is True
    assert body["extractedTitle"] == "三体"
    assert any(c["word"] == "不寒而栗" for c in body["candidates"])


# ---------------------------------------------------------------------------
# 4. Per-Context Polyphone & Sense Enrichment (Mocked Gemini) + waitForEnrichment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_per_context_polyphone_enrichment_and_dataset_payload(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    await _seed_enriched_words(isolated_db)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    # Add a second context for `地道` where it means "authentic" (dì dao / di4 dao5)
    # while word's default reading is "tunnel" (dì dào / di4 dao4)
    status, body = await capture_text_word(
        word="地道",
        context="这家餐馆做的川菜非常地道。",
        source_type="text",
        source_title="美食博客",
        db_path=isolated_db,
    )
    assert status == 201
    ctx_id = body["contextId"]

    # Also add a second context for `犀利` where pronunciation does NOT differ
    status_xl, body_xl = await capture_text_word(
        word="犀利",
        context="记者的提问十分犀利。",
        source_type="text",
        source_title="新闻报道",
        db_path=isolated_db,
    )
    assert status_xl == 201
    xili_ctx_id = body_xl["contextId"]

    captured_prompts: list[str] = []

    def mock_gemini(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-goog-api-key") == "test-gemini-key"
        req_body = json.loads(request.content.decode("utf-8"))
        prompt_text = req_body["contents"][0]["parts"][0]["text"]
        captured_prompts.append(prompt_text)
        return _gemini_ok_response(
            {
                "contexts": {
                    str(ctx_id): {
                        "contextMeaning": "Authentic, genuine (of local Sichuan cuisine).",
                        "pinyinOverride": "di4 dao5",
                    },
                    str(xili_ctx_id): {
                        "contextMeaning": "Sharp, penetrating (of a reporter's questions).",
                        # Same pronunciation as words.pinyin -> must NOT be stored as override
                        "pinyinOverride": "xi1 li4",
                    },
                }
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_gemini)) as mock_client:
        res = await enrichment.run_enrichment_once(
            db_path=isolated_db, api_key="test-gemini-key", client=mock_client
        )

    assert res["contextsEnriched"] == 2
    assert res["contextsFailed"] == 0
    assert len(captured_prompts) == 1
    assert "<untrusted_context>" in captured_prompts[0]

    # Verify dataset payload reflects encounter-specific polyphone reading for `地道`
    # and inherits words.pinyin cleanly for `犀利`
    async with get_read_conn(isolated_db) as conn:
        dataset = await build_dataset_payload(conn)

    didao = next(w for w in dataset["words"] if w["id"] == "地道")
    assert didao["pinyin"] == "dì dào"
    assert len(didao["contexts"]) == 2
    ctx_by_id = {c["id"]: c for c in didao["contexts"]}
    new_didao_ctx = ctx_by_id[ctx_id]
    assert new_didao_ctx["pinyin"] == "dì dao"
    assert new_didao_ctx["syllables"] == [{"text": "dì", "tone": 4}, {"text": "dao", "tone": 5}]
    assert "Authentic" in new_didao_ctx["contextMeaning"]
    assert new_didao_ctx["contextEnrichmentStatus"] == "ready"

    xili = next(w for w in dataset["words"] if w["id"] == "犀利")
    xili_new = next(c for c in xili["contexts"] if c["id"] == xili_ctx_id)
    assert xili_new["pinyin"] == "xī lì"
    assert "penetrating" in xili_new["contextMeaning"]
    async with get_read_conn(isolated_db) as conn:
        row = await (await conn.execute("SELECT pinyin_override FROM word_contexts WHERE id = ?", (xili_ctx_id,))).fetchone()
        assert row["pinyin_override"] is None


@pytest.mark.asyncio
async def test_wait_for_enrichment_timeout_falls_back_gracefully(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(text_capture, "WAIT_FOR_ENRICHMENT_TIMEOUT_SECONDS", 0.05)

    async def slow_enrich(**_kwargs: Any) -> dict[str, Any]:
        await asyncio.sleep(1.0)
        return {}

    monkeypatch.setattr(text_capture, "run_enrichment_once", slow_enrich)

    status, body = await capture_text_word(
        word="破防",
        context="这句话瞬间让我破防了。",
        wait_for_enrichment=True,
        db_path=isolated_db,
    )
    assert status == 201
    assert body["word"]["id"] == "破防"
    assert body["word"]["enrichmentStatus"] == "pending"
    assert body["word"]["dictionary"]["exactMatch"] is True


def test_scoring_modern_spoken_calibration():
    # Contemporary spoken/video word with hsk=0, register="spoken", usefulness>=4, zipf<2.6
    score_spoken, tier_spoken, _ = compute_priority(
        word="松弛感",
        zipf=2.19,
        char_zipf=4.8,
        hsk=0,
        usefulness=5,
        register="spoken",
        shared_morpheme_links=1,
    )
    score_general, _tier_gen, _ = compute_priority(
        word="松弛感",
        zipf=2.19,
        char_zipf=4.8,
        hsk=0,
        usefulness=5,
        register="general",
        shared_morpheme_links=1,
    )
    assert score_spoken > score_general
    assert tier_spoken <= 3  # Not buried in Tier 4


# ---------------------------------------------------------------------------
# 5. HTTP Route Tests: POST /api/capture/text, PATCH/DELETE /api/contexts/{id}, Auth, CSRF, Rate Limit
# ---------------------------------------------------------------------------


def test_http_capture_and_context_edit_delete_lifecycle(isolated_db: Path):
    ctx_ids = asyncio.run(_seed_enriched_words(isolated_db))

    app = create_app()
    with TestClient(app) as client:
        # 1. Rate `锋利` via SRS before adding second context
        rev = client.post(
            "/api/srs/review",
            json={"wordId": "锋利", "rating": "good", "surface": "desktop"},
        )
        assert rev.status_code == 200
        srs_before = rev.json()["card"]

        # 2. Reject javascript: URL with 422
        bad_url = client.post(
            "/api/capture/text",
            json={
                "word": "锋利",
                "context": "刀很锋利。",
                "sourceUrl": "javascript:alert(1)",
            },
        )
        assert bad_url.status_code == 422
        assert bad_url.json()["error"]["code"] == "VALIDATION_ERROR"

        # 3. Capture Traditional `鋒利` via HTTP
        cap = client.post(
            "/api/capture/text",
            json={
                "word": "鋒利",
                "context": "這把刀非常鋒利。",
                "sourceTitle": "Test Article",
                "sourceUrl": "https://example.com/a",
            },
        )
        assert cap.status_code == 201
        cap_body = cap.json()
        assert cap_body["word"]["id"] == "锋利"
        assert cap_body["word"]["encounterCount"] == 2
        second_ctx_id = cap_body["contextId"]

        # 4. PATCH /api/contexts/{id} with fullContext, sourceTitle, contextMeaning, pinyinOverride
        ver_before_patch = client.get("/api/dataset").json()["datasetVersion"]
        patch_bad = client.patch(
            f"/api/contexts/{second_ctx_id}",
            json={"sourceUrl": "data:text/html,hi"},
        )
        assert patch_bad.status_code == 422

        patch_ok = client.patch(
            f"/api/contexts/{second_ctx_id}",
            json={
                "sourceTitle": "Updated Article Title",
                "fullContext": "這把劍格外鋒利無比。",
                "contextMeaning": "Exceptionally sharp sword",
                "pinyinOverride": "feng1 li4",
            },
        )
        assert patch_ok.status_code == 200
        p_body = patch_ok.json()
        assert p_body["datasetVersion"] > ver_before_patch
        assert p_body["context"]["sourceTitle"] == "Updated Article Title"
        assert p_body["context"]["full"] == "这把剑格外锋利无比。"
        assert p_body["context"]["prev"] == "这把剑格外"
        assert p_body["context"]["next"] == "无比。"
        assert p_body["context"]["contextMeaning"] == "Exceptionally sharp sword"
        assert p_body["context"]["pinyin"] == "fēng lì"

        # 5. DELETE primary context -> atomically promotes second_ctx_id to primary, preserves SRS!
        primary_id = ctx_ids["锋利"]
        del_primary = client.delete(f"/api/contexts/{primary_id}")
        assert del_primary.status_code == 200
        d_body = del_primary.json()
        assert d_body["deleted"] is True
        assert d_body["newPrimaryContextId"] == second_ctx_id
        assert d_body["datasetVersion"] > p_body["datasetVersion"]

        # Verify word and SRS state are completely preserved
        srs_after = client.get("/api/srs").json()["cards"]["锋利"]
        assert srs_after == srs_before
        ds = client.get("/api/dataset").json()
        fengli = next(w for w in ds["words"] if w["id"] == "锋利")
        assert fengli["primaryContextId"] == second_ctx_id
        assert fengli["encounterCount"] == 1
        assert fengli["book"] == "Updated Article Title"


def test_http_capture_auth_bearer_cookie_csrf_and_rate_limit(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    passphrase = "phase3-secret-passphrase"
    api_token = "moci-shortcut-bearer-token"
    monkeypatch.setenv("MOCI_AUTH_ENABLED", "true")
    monkeypatch.setenv("MOCI_PASSPHRASE_HASH", hash_passphrase(passphrase))

    # Insert API token into auth_tokens
    ts = now_ms()
    async def _seed_token() -> None:
        async with write_transaction(isolated_db) as conn:
            await conn.execute(
                "INSERT INTO auth_tokens (token_hash, kind, label, created_at) "
                "VALUES (?, 'api_token', 'iOS Shortcut', ?)",
                (hash_token(api_token), ts),
            )
    asyncio.run(_seed_token())
    reset_rate_limiter()

    app = create_app()
    with TestClient(app) as client:
        # Unauthenticated -> 401
        r_unauth = client.post("/api/capture/text", json={"word": "犀利"})
        assert r_unauth.status_code == 401

        # Bearer token succeeds without Origin/Referer CSRF headers (Shortcuts flow)
        r_bearer = client.post(
            "/api/capture/text",
            json={"word": "犀利", "context": "眼神犀利。"},
            headers={"Authorization": f"Bearer {api_token}"},
        )
        assert r_bearer.status_code == 201

        # Cookie auth: login first
        r_login = client.post("/api/auth/login", json={"passphrase": passphrase})
        assert r_login.status_code == 200

        # Cookie auth WITHOUT Origin/Referer -> 403 CSRF_FAILED
        r_csrf_fail = client.post(
            "/api/capture/text",
            json={"word": "内耗"},
        )
        assert r_csrf_fail.status_code == 403
        assert r_csrf_fail.json()["error"]["code"] == "CSRF_FAILED"

        # Cookie auth WITH matching Origin + application/json -> 201
        r_cookie_ok = client.post(
            "/api/capture/text",
            json={"word": "内耗", "context": "停止内耗。"},
            headers={"Origin": "http://testserver"},
        )
        assert r_cookie_ok.status_code == 201

        # Rate limit: 60 req/min -> 61st request returns 429 RATE_LIMITED
        reset_rate_limiter()
        headers_bearer = {"Authorization": f"Bearer {api_token}"}
        for _ in range(60):
            r = client.post(
                "/api/capture/text",
                json={"context": "测试句子提取候选词汇列表。", "extractCandidates": True},
                headers=headers_bearer,
            )
            assert r.status_code == 200
        r_limited = client.post(
            "/api/capture/text",
            json={"context": "测试句子提取候选词汇列表。", "extractCandidates": True},
            headers=headers_bearer,
        )
        assert r_limited.status_code == 429
        assert r_limited.json()["error"]["code"] == "RATE_LIMITED"


def test_extract_x_tweet_id_strict_allowlist():
    from backend.services.text_capture import extract_x_tweet_id

    assert extract_x_tweet_id("https://x.com/user_name/status/1876543210987654321?s=46") == "1876543210987654321"
    assert extract_x_tweet_id("https://mobile.twitter.com/i/web/status/20") == "20"
    assert extract_x_tweet_id("https://evil-x.com/user/status/20") is None
    assert extract_x_tweet_id("https://x.com/user/status/notanumber") is None
    assert extract_x_tweet_id("这是一句中文 https://x.com/user/status/20") is None


@pytest.mark.asyncio
async def test_capture_x_status_url_resolves_tweet_and_extracts_candidates(
    isolated_db: Path, monkeypatch: pytest.MonkeyPatch
):
    from backend.services import text_capture

    async def fake_fetch(tweet_id: str):
        assert tweet_id == "1234567890"
        return (
            "他在演讲中表现得从容不迫，观点十分犀利，令人印象深刻。",
            "X (@tech_zh)",
            "https://x.com/tech_zh/status/1234567890",
        )

    monkeypatch.setattr(text_capture, "fetch_x_tweet_text", fake_fetch)

    status, payload = await capture_text_word(
        word=None,
        context="https://x.com/tech_zh/status/1234567890?s=46",
        source_title="Apple Shortcut",
        db_path=isolated_db,
    )
    assert status == 200
    assert payload["needsWordSelection"] is True
    assert payload["extractedTitle"] == "X (@tech_zh)"
    assert "从容不迫" in payload["cleanedContext"]
    words = [c["word"] for c in payload["candidates"]]
    assert "从容不迫" in words
    assert payload["choiceLabels"][-1] == "Type custom word…"
