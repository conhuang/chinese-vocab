"""Idempotent Phase 1 -> Phase 2 SQLite migration script (SPEC §4.3).

Imports:
- 18 semantic clusters from `pipeline/clusters_meta.json`
- 349 words & Kobo contexts from `vocabulary_builder.sqlite3` + `pipeline/enrichments.json`
into `data/moci.sqlite3` (or `--target-db`), preserving `words.seq`, converting
KOReader epoch seconds to ms, keeping KOReader `reviewCount`/`streakCount` strictly
informational (zero `srs_state` seeding), and verifying ±0.1 priority score parity
against `data/vocab_data.json`.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from backend.config import ROOT_DIR, get_settings
from backend.db import init_db_sync, now_ms, open_sync_connection
from backend.scoring import (
    clean_context,
    compute_dedup_hash,
    compute_word_zipf,
    get_pinyin_data,
    load_cedict,
    lookup_dictionary,
    normalize_text,
    recompute_all_rankings_sync,
)

DEFAULT_KOREADER_DB = ROOT_DIR / "vocabulary_builder.sqlite3"
DEFAULT_ENRICHMENTS = ROOT_DIR / "pipeline" / "enrichments.json"
DEFAULT_CLUSTERS_META = ROOT_DIR / "pipeline" / "clusters_meta.json"
DEFAULT_PHASE1_JSON = ROOT_DIR / "data" / "vocab_data.json"


def migrate_phase1(
    *,
    koreader_db: Path = DEFAULT_KOREADER_DB,
    enrichments_path: Path = DEFAULT_ENRICHMENTS,
    clusters_meta_path: Path = DEFAULT_CLUSTERS_META,
    target_db: Path | None = None,
    phase1_json: Path | None = DEFAULT_PHASE1_JSON,
    verify_parity: bool = True,
) -> dict[str, Any]:
    """Run idempotent Phase 1 data migration into MoCi SQLite database."""
    if not koreader_db.exists():
        raise FileNotFoundError(f"Missing KOReader SQLite DB: {koreader_db}")
    if not clusters_meta_path.exists():
        raise FileNotFoundError(f"Missing clusters metadata: {clusters_meta_path}")
    if not enrichments_path.exists():
        raise FileNotFoundError(f"Missing enrichments JSON: {enrichments_path}")

    db_path = target_db if target_db is not None else get_settings().db_path
    init_db_sync(db_path)

    cedict = load_cedict()
    enrichments: dict[str, Any] = json.loads(enrichments_path.read_text(encoding="utf-8"))
    clusters_meta: list[dict[str, Any]] = json.loads(clusters_meta_path.read_text(encoding="utf-8"))
    valid_cluster_ids = {c["id"] for c in clusters_meta}
    default_cluster_id = clusters_meta[0]["id"] if clusters_meta else None

    src_conn = sqlite3.connect(f"file:{koreader_db}?mode=ro", uri=True)
    try:
        rows = src_conn.execute(
            """
            SELECT v.word, t.name, v.create_time, v.review_time, v.due_time,
                   v.review_count, v.streak_count, v.prev_context, v.next_context
            FROM vocabulary v
            LEFT JOIN title t ON v.title_id = t.id
            ORDER BY v.create_time ASC
            """
        ).fetchall()
    finally:
        src_conn.close()

    all_words_set = {r[0] for r in rows}
    now = now_ms()

    clusters_inserted = 0
    words_inserted = 0
    contexts_inserted = 0
    cedict_exact_count = 0

    conn = open_sync_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")

        # 1. Insert semantic clusters idempotently
        for c in clusters_meta:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO semantic_clusters
                  (id, name, zh_name, summary, contrast_guides_json,
                   word_count_at_guide_refresh, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 0, 1, ?, ?)
                """,
                (
                    c["id"],
                    c["name"],
                    c["zhName"],
                    c.get("summary", ""),
                    json.dumps(c.get("contrastGuides", []), ensure_ascii=False),
                    now,
                    now,
                ),
            )
            if cur.rowcount:
                clusters_inserted += 1

        # 2. Insert words + Kobo contexts idempotently
        for seq, r in enumerate(rows, 1):
            (
                raw_word,
                book,
                create_time,
                review_time,
                due_time,
                review_count,
                streak_count,
                prev_ctx,
                next_ctx,
            ) = r

            # Preserve exact Phase 1 headword ID (already Simplified in Phase 1 dataset)
            word_id = raw_word
            enr = enrichments.get(word_id) or {}
            has_enrichment = bool(enr)

            zipf, char_zipf = compute_word_zipf(word_id)
            hsk = int(enr.get("hsk", 0) or 0)
            usefulness = int(enr.get("usefulness", 3) or 3)
            register = str(enr.get("register") or "general")
            cluster_id = enr.get("clusterId")
            if cluster_id not in valid_cluster_ids:
                cluster_id = default_cluster_id

            pinyin_override = enr.get("pinyinOverride") or None
            pinyin_info = get_pinyin_data(word_id, pinyin_override)
            dict_info = lookup_dictionary(word_id, pinyin_info["pinyin"], cedict)
            if dict_info["exactMatch"]:
                cedict_exact_count += 1

            contrast_words = [
                cw for cw in (enr.get("contrastWords") or []) if cw in all_words_set and cw != word_id
            ]

            created_at_ms = int(create_time) * 1000 if create_time else now
            book_title = book or "Unknown"

            cleaned_ctx = clean_context(prev_ctx or "", word_id, next_ctx or "")
            simp_prev = normalize_text(cleaned_ctx["prev"])
            simp_next = normalize_text(cleaned_ctx["next"])
            simp_full = f"{simp_prev}{word_id}{simp_next}"

            dedup_hash = compute_dedup_hash(
                source_type="kobo",
                word_id=word_id,
                source_title=book_title,
                full_context=simp_full,
            )

            w_cur = conn.execute(
                """
                INSERT OR IGNORE INTO words (
                  id, word, seq, pinyin, syllables_json, pinyin_override,
                  pos, meaning, context_meaning, usage_note, full_expression,
                  hsk, usefulness, register, zipf, char_zipf,
                  priority_score, priority_tier, score_breakdown_json,
                  priority_rank, study_order, cluster_id,
                  contrast_words_json, contrast_note, dictionary_json,
                  primary_context_id, enrichment_status, enrichment_error,
                  enrichment_attempts, next_enrichment_at, enriched_model, enriched_at,
                  archived, created_at, updated_at
                ) VALUES (
                  ?, ?, ?, ?, ?, ?,
                  ?, ?, ?, ?, ?,
                  ?, ?, ?, ?, ?,
                  0.0, 3, '{}',
                  0, 0, ?,
                  ?, ?, ?,
                  NULL, ?, NULL,
                  0, 0, ?, ?,
                  0, ?, ?
                )
                """,
                (
                    word_id,
                    word_id,
                    seq,
                    pinyin_info["pinyin"],
                    json.dumps(pinyin_info["syllables"], ensure_ascii=False),
                    pinyin_override,
                    str(enr.get("pos") or ""),
                    str(enr.get("meaning") or ""),
                    str(enr.get("contextMeaning") or ""),
                    str(enr.get("usageNote") or ""),
                    enr.get("fullExpression"),
                    hsk,
                    usefulness,
                    register,
                    zipf,
                    char_zipf,
                    cluster_id,
                    json.dumps(contrast_words, ensure_ascii=False),
                    str(enr.get("contrastNote") or ""),
                    json.dumps(dict_info, ensure_ascii=False),
                    "ready" if has_enrichment else "pending",
                    "phase1-import" if has_enrichment else None,
                    now if has_enrichment else None,
                    created_at_ms,
                    now,
                ),
            )
            if w_cur.rowcount:
                words_inserted += 1

            c_cur = conn.execute(
                """
                INSERT OR IGNORE INTO word_contexts (
                  word_id, source_type, source_title, source_author, source_url,
                  prev_context, matched_text, next_context, full_context,
                  context_meaning, pinyin_override, syllables_json,
                  context_enrichment_status,
                  video_platform, video_id, video_timestamp_sec, caption_source,
                  koreader_create_time, koreader_review_time, koreader_due_time,
                  koreader_review_count, koreader_streak_count,
                  dedup_hash, captured_at
                ) VALUES (
                  ?, 'kobo', ?, NULL, NULL,
                  ?, ?, ?, ?,
                  ?, NULL, NULL,
                  'ready',
                  NULL, NULL, NULL, NULL,
                  ?, ?, ?,
                  ?, ?,
                  ?, ?
                )
                """,
                (
                    word_id,
                    book_title,
                    simp_prev,
                    raw_word,
                    simp_next,
                    simp_full,
                    str(enr.get("contextMeaning") or "") or None,
                    int(create_time) if create_time is not None else None,
                    int(review_time) if review_time is not None else None,
                    int(due_time) if due_time is not None else None,
                    int(review_count or 0),
                    int(streak_count or 0),
                    dedup_hash,
                    created_at_ms,
                ),
            )
            if c_cur.rowcount:
                contexts_inserted += 1
                ctx_id = int(c_cur.lastrowid)
                conn.execute(
                    "UPDATE words SET primary_context_id = ? "
                    "WHERE id = ? AND primary_context_id IS NULL",
                    (ctx_id, word_id),
                )

        # 3. Recompute rankings & record initial cluster word counts for guide refresh tracking
        recompute_all_rankings_sync(conn)

        conn.execute(
            """
            UPDATE semantic_clusters
            SET word_count_at_guide_refresh = (
                SELECT COUNT(*) FROM words
                WHERE words.cluster_id = semantic_clusters.id AND words.archived = 0
            )
            WHERE word_count_at_guide_refresh = 0
            """
        )

        # Bump dataset_version if anything was inserted
        if clusters_inserted or words_inserted or contexts_inserted:
            row = conn.execute(
                "SELECT value FROM app_meta WHERE key = 'dataset_version'"
            ).fetchone()
            ver = int(row["value"]) if row else 1
            conn.execute(
                "INSERT INTO app_meta (key, value) VALUES ('dataset_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(ver + 1),),
            )

        conn.execute("COMMIT")

        # 4. Collect final DB counts
        total_words = int(conn.execute("SELECT COUNT(*) FROM words WHERE archived = 0").fetchone()[0])
        total_clusters = int(
            conn.execute("SELECT COUNT(*) FROM semantic_clusters WHERE is_active = 1").fetchone()[0]
        )
        srs_rows_count = int(conn.execute("SELECT COUNT(*) FROM srs_state").fetchone()[0])

        # 5. Verify ±0.1 priority score parity against Phase 1 `data/vocab_data.json`
        max_score_diff = 0.0
        parity_mismatches: list[dict[str, Any]] = []
        if verify_parity and phase1_json and phase1_json.exists():
            p1 = json.loads(phase1_json.read_text(encoding="utf-8"))
            p1_scores = {w["id"]: float(w["priorityScore"]) for w in p1.get("words", [])}
            db_scores = {
                r["id"]: float(r["priority_score"])
                for r in conn.execute("SELECT id, priority_score FROM words WHERE archived = 0").fetchall()
            }
            for wid, expected_score in p1_scores.items():
                actual_score = db_scores.get(wid)
                if actual_score is None:
                    parity_mismatches.append({"word": wid, "expected": expected_score, "actual": None})
                    continue
                diff = round(abs(actual_score - expected_score), 4)
                if diff > max_score_diff:
                    max_score_diff = diff
                if diff > 0.1 + 1e-9:
                    parity_mismatches.append(
                        {"word": wid, "expected": expected_score, "actual": actual_score, "diff": diff}
                    )
    finally:
        conn.close()

    return {
        "targetDb": str(db_path),
        "clustersInserted": clusters_inserted,
        "wordsInserted": words_inserted,
        "contextsInserted": contexts_inserted,
        "totalWords": total_words,
        "totalClusters": total_clusters,
        "cedictExactMatches": cedict_exact_count,
        "srsStateCount": srs_rows_count,
        "maxScoreDiff": max_score_diff,
        "parityMismatches": parity_mismatches,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate Phase 1 MoCi data into SQLite.")
    parser.add_argument("--koreader-db", type=Path, default=DEFAULT_KOREADER_DB)
    parser.add_argument("--enrichments", type=Path, default=DEFAULT_ENRICHMENTS)
    parser.add_argument("--clusters-meta", type=Path, default=DEFAULT_CLUSTERS_META)
    parser.add_argument("--target-db", type=Path, default=None)
    parser.add_argument("--phase1-json", type=Path, default=DEFAULT_PHASE1_JSON)
    parser.add_argument("--skip-parity-check", action="store_true")
    args = parser.parse_args(argv)

    result = migrate_phase1(
        koreader_db=args.koreader_db,
        enrichments_path=args.enrichments,
        clusters_meta_path=args.clusters_meta,
        target_db=args.target_db,
        phase1_json=args.phase1_json,
        verify_parity=not args.skip_parity_check,
    )

    print(f"Migrated Phase 1 -> {result['targetDb']}")
    print(f"  Clusters: {result['totalClusters']} (inserted {result['clustersInserted']})")
    print(f"  Words:    {result['totalWords']} (inserted {result['wordsInserted']})")
    print(f"  Contexts: inserted {result['contextsInserted']}")
    print(f"  CC-CEDICT exact matches: {result['cedictExactMatches']} / {result['totalWords']}")
    print(f"  SRS state rows: {result['srsStateCount']} (KOReader history kept informational)")
    print(f"  Max priorityScore diff vs Phase 1: {result['maxScoreDiff']:.3f}")

    if result["parityMismatches"]:
        print(
            f"ERROR: {len(result['parityMismatches'])} priority score mismatches > ±0.1: "
            f"{result['parityMismatches'][:5]}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
