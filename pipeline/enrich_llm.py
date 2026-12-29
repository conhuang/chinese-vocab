#!/usr/bin/env python3
"""
Incremental LLM Enrichment & Dynamic Clustering Script
Model: Gemini Helium (Low thinking level) via Gemini API

Features:
- Loads .env from project root automatically (gitignored, safe for local keys).
- Dictionary-grounded: feeds CC-CEDICT entries + exact Kobo book sentence into Gemini Helium (low).
- Incremental: only enriches words not yet present in pipeline/enrichments.json.
- Dynamic clustering:
  - New words can automatically spawn a new semantic cluster if they don't fit existing themes.
  - `--auto-split`: splits any oversized cluster (>35 words) into tighter sub-clusters with fresh contrast guides.
- `--smoke-test`: tests live Gemini Helium (low) API connectivity on 2 sample words without modifying files.

Usage:
    .venv/bin/python pipeline/enrich_llm.py --smoke-test
    .venv/bin/python pipeline/enrich_llm.py
    .venv/bin/python pipeline/enrich_llm.py --auto-split
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import process_vocab

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
DB_PATH = ROOT / "vocabulary_builder.sqlite3"
ENRICHMENTS_PATH = ROOT / "pipeline" / "enrichments.json"
CLUSTERS_META_PATH = ROOT / "pipeline" / "clusters_meta.json"


def load_dotenv(path: Path) -> None:
    """Minimal stdlib .env loader (does not overwrite existing environment variables)."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ and val:
            os.environ[key] = val


load_dotenv(ENV_PATH)

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-helium")
GEMINI_THINKING_LEVEL = os.environ.get("GEMINI_THINKING_LEVEL", "low")
GEMINI_FALLBACK_MODELS = [
    m.strip()
    for m in os.environ.get(
        "GEMINI_FALLBACK_MODELS",
        "gemini-4-helium,gemini-3.5-flash-lite,gemini-2.5-flash",
    ).split(",")
    if m.strip()
]


def build_generation_config(model: str) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "responseMimeType": "application/json",
        "temperature": 0.2,
    }
    if model.startswith("gemini-2.5"):
        cfg["thinkingConfig"] = {"thinkingBudget": 1024 if GEMINI_THINKING_LEVEL == "low" else 0}
    else:
        cfg["thinkingConfig"] = {"thinkingLevel": GEMINI_THINKING_LEVEL}
    return cfg


def call_gemini(prompt: str, api_key: str, max_retries_per_model: int = 2) -> dict[str, Any]:
    import time

    models_to_try = [GEMINI_MODEL] + [m for m in GEMINI_FALLBACK_MODELS if m != GEMINI_MODEL]
    last_err: Exception | None = None

    for model in models_to_try:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={api_key}"
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": build_generation_config(model),
        }
        data_bytes = json.dumps(body).encode("utf-8")

        for attempt in range(1, max_retries_per_model + 1):
            req = urllib.request.Request(
                url,
                data=data_bytes,
                headers={"Content-Type": "application/json"},
            )
            t0 = time.time()
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                dt = time.time() - t0
                usage = payload.get("usageMetadata", {})
                print(
                    f"  [{model}/{GEMINI_THINKING_LEVEL}] {dt:.1f}s "
                    f"(prompt={usage.get('promptTokenCount')}, "
                    f"thought={usage.get('thoughtsTokenCount')}, "
                    f"out={usage.get('candidatesTokenCount')})"
                )
                text = payload["candidates"][0]["content"]["parts"][0]["text"]
                return json.loads(text)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                last_err = RuntimeError(f"Gemini API ({model}) HTTP {exc.code}: {detail}")
                if exc.code in (429, 500, 503, 504):
                    if attempt < max_retries_per_model:
                        wait_s = 3 * attempt
                        print(f"  ! {model} HTTP {exc.code} (attempt {attempt}/{max_retries_per_model}); retrying in {wait_s}s...")
                        time.sleep(wait_s)
                        continue
                    print(f"  ! {model} unavailable (HTTP {exc.code}); falling back to next model...")
                    break
                raise last_err from exc
            except (TimeoutError, urllib.error.URLError) as exc:
                last_err = exc
                if attempt < max_retries_per_model:
                    wait_s = 3 * attempt
                    print(f"  ! {model} timeout/network error (attempt {attempt}/{max_retries_per_model}); retrying in {wait_s}s...")
                    time.sleep(wait_s)
                    continue
                print(f"  ! {model} timed out; falling back to next model...")
                break

    raise RuntimeError(f"All Gemini models failed ({models_to_try}): {last_err}")


def run_smoke_test(api_key: str) -> None:
    print(f"Testing live Gemini API: model={GEMINI_MODEL}, thinkingLevel={GEMINI_THINKING_LEVEL}...")
    prompt = """Return a JSON object with keys "status" ("ok"), "model_check" (brief 5-word confirmation), and "sample" mapping "犀利" to {"contextMeaning": "incisive/piercing eyes", "contrastWith": "锋利"}."""
    res = call_gemini(prompt, api_key)
    print("Smoke test succeeded:")
    print(json.dumps(res, ensure_ascii=False, indent=2))


def auto_split_oversized_clusters(api_key: str, max_size: int = 35) -> bool:
    enrichments: dict[str, Any] = json.loads(ENRICHMENTS_PATH.read_text(encoding="utf-8"))
    clusters: list[dict[str, Any]] = json.loads(CLUSTERS_META_PATH.read_text(encoding="utf-8"))

    by_cluster: dict[str, list[str]] = {c["id"]: [] for c in clusters}
    for word, info in enrichments.items():
        cid = info.get("clusterId")
        if cid in by_cluster:
            by_cluster[cid].append(word)

    oversized = [c for c in clusters if len(by_cluster.get(c["id"], [])) > max_size]
    if not oversized:
        print(f"No clusters exceed {max_size} words. Nothing to split.")
        return False

    existing_ids = {c["id"] for c in clusters}
    updated_clusters: list[dict[str, Any]] = []
    changed = False

    for c in clusters:
        c_words = by_cluster.get(c["id"], [])
        if len(c_words) <= max_size:
            updated_clusters.append(c)
            continue

        print(f"Splitting oversized cluster '{c['zhName']}' ({len(c_words)} words) via {GEMINI_MODEL} ({GEMINI_THINKING_LEVEL})...")
        word_lines = "\n".join(
            f"- {w}: {enrichments[w].get('meaning', '')} | {enrichments[w].get('contextMeaning', '')}"
            for w in c_words
        )
        prompt = f"""This Chinese vocabulary cluster has grown to {len(c_words)} words and should be split into 2 or 3 tighter, learner-friendly semantic sub-clusters (each ideally 12-25 words).

Original cluster: {c['zhName']} / {c['name']} — {c['summary']}

Words in this cluster:
{word_lines}

Return a JSON object with:
1. "subclusters": array of 2-3 objects, each with:
   - "id": unique kebab-case ID (do not reuse these existing IDs: {sorted(existing_ids - {c['id']})})
   - "name": concise English title
   - "zhName": concise Chinese title (4-7 chars)
   - "summary": 1-sentence description
   - "contrastGuides": array of 1-3 objects {{"words": ["w1", "w2"], "note": "concise English explanation (with inline Chinese + pinyin) contrasting genuinely similar or confusable words in this sub-cluster"}} using ONLY words from this cluster
2. "assignments": object mapping EVERY SINGLE ONE of the {len(c_words)} words above to one of your new subcluster IDs.
"""
        res = call_gemini(prompt, api_key)
        subclusters = res.get("subclusters") or []
        assignments = res.get("assignments") or {}
        sub_ids = {sc["id"] for sc in subclusters if sc.get("id")}

        if len(subclusters) < 2 or not sub_ids:
            print(f"  ! Skipping split for {c['id']}: invalid subclusters response.")
            updated_clusters.append(c)
            continue

        missing = [w for w in c_words if assignments.get(w) not in sub_ids]
        if missing:
            # Assign any stragglers to the first subcluster so no word is orphaned
            fallback_id = subclusters[0]["id"]
            for w in missing:
                assignments[w] = fallback_id

        for w in c_words:
            enrichments[w]["clusterId"] = assignments[w]

        for sc in subclusters:
            existing_ids.add(sc["id"])
            updated_clusters.append(sc)
            cnt = sum(1 for w in c_words if assignments[w] == sc["id"])
            print(f"  + {sc['zhName']} ({sc['id']}): {cnt} words")
        changed = True

    if changed:
        CLUSTERS_META_PATH.write_text(
            json.dumps(updated_clusters, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        ENRICHMENTS_PATH.write_text(
            json.dumps(enrichments, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return changed


def enrich_pending(api_key: str) -> bool:
    enrichments: dict[str, Any] = (
        json.loads(ENRICHMENTS_PATH.read_text(encoding="utf-8"))
        if ENRICHMENTS_PATH.exists()
        else {}
    )
    clusters: list[dict[str, Any]] = json.loads(
        CLUSTERS_META_PATH.read_text(encoding="utf-8")
    )
    cedict = process_vocab.load_cedict()

    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT word, prev_context, next_context FROM vocabulary ORDER BY create_time ASC"
    ).fetchall()
    conn.close()

    all_words = [r[0] for r in rows]
    pending = [r for r in rows if r[0] not in enrichments]

    if not pending:
        print("All words in vocabulary_builder.sqlite3 are already enriched.")
        return False

    batch_size = 25
    for i in range(0, len(pending), batch_size):
        batch = pending[i : i + batch_size]
        cluster_summary = "\n".join(
            f"- {c['id']}: {c['zhName']} / {c['name']} ({c['summary']})"
            for c in clusters
        )
        items_lines = []
        for w, p, n in batch:
            dict_info = process_vocab.lookup_dictionary(w, "", cedict)
            gloss_preview = "; ".join(
                f"[{e['pinyin']}] {', '.join(e['definitions'][:3])}"
                for e in dict_info["entries"][:2]
            ) or "(no direct CC-CEDICT entry)"
            items_lines.append(
                f"- {w} | dict: {gloss_preview} | context: {(p or '')[-30:]}【{w}】{(n or '')[:30]}"
            )
        items_text = "\n".join(items_lines)

        prompt = f"""You are enriching Simplified Chinese vocabulary saved from a Kobo e-reader.
Each word below includes its CC-CEDICT dictionary entry AND the exact sentence from the user's book.

Return a JSON object with two keys:
1. "newClusters": array (usually empty; ONLY add a new cluster if words clearly belong to a new topic not covered by existing clusters). Each item:
   {{"id": "kebab-case-id", "name": "English Name", "zhName": "中文名", "summary": "1-sentence description", "contrastGuides": []}}
2. "words": object mapping each word to:
{{
  "pos": "concise part of speech",
  "meaning": "concise general English summary",
  "contextMeaning": "disambiguated explanation of what this word means specifically in the saved sentence",
  "hsk": 1-9 (HSK 3.0 estimate, or 0 for proper nouns/slang/rare jargon),
  "usefulness": 1-5 (5=essential everyday/news, 1=ultra-rare/niche),
  "register": "spoken|general|written|literary|technical|idiom",
  "clusterId": "existing cluster ID below OR one from your newClusters",
  "pinyinOverride": "space-separated tone-numbered pinyin ONLY if polyphone/context reading differs from default, else null",
  "fullExpression": "full idiom/compound if saved word is a fragment or typo, else null",
  "usageNote": "short practical collocation/grammar note",
  "contrastWords": ["0-3 closely related/confusable words from existing deck"],
  "contrastNote": "1-sentence nuance contrast with confusable words if helpful, else empty string"
}}

Existing clusters:
{cluster_summary}

Existing deck words (for contrastWords): {", ".join(all_words)}

Words to enrich:
{items_text}
"""
        print(
            f"Enriching batch {i // batch_size + 1} ({len(batch)} words) "
            f"via {GEMINI_MODEL} (thinkingLevel={GEMINI_THINKING_LEVEL})..."
        )
        result = call_gemini(prompt, api_key)

        new_clusters = result.get("newClusters") or []
        existing_ids = {c["id"] for c in clusters}
        for nc in new_clusters:
            if nc.get("id") and nc["id"] not in existing_ids:
                clusters.append(nc)
                existing_ids.add(nc["id"])
                print(f"  + Spawned new cluster: {nc['zhName']} ({nc['id']})")
        if new_clusters:
            CLUSTERS_META_PATH.write_text(
                json.dumps(clusters, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        words_payload = result.get("words") if "words" in result else result
        enrichments.update(words_payload)
        ENRICHMENTS_PATH.write_text(
            json.dumps(enrichments, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Incremental Gemini Helium Low enrichment & clustering")
    parser.add_argument("--smoke-test", action="store_true", help="Test Gemini API connectivity on a tiny prompt")
    parser.add_argument("--auto-split", action="store_true", help="Split clusters larger than --max-cluster-size")
    parser.add_argument("--max-cluster-size", type=int, default=35, help="Threshold for --auto-split (default: 35)")
    args = parser.parse_args()

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print(
            f"GEMINI_API_KEY is not set. Add it to {ENV_PATH} (see .env.example) or export it in your shell.",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.smoke_test:
        run_smoke_test(api_key)
        return

    changed = enrich_pending(api_key)
    if args.auto_split:
        changed = auto_split_oversized_clusters(api_key, max_size=args.max_cluster_size) or changed

    if changed:
        print("Re-running process_vocab.py...")
        process_vocab.main()


if __name__ == "__main__":
    main()
