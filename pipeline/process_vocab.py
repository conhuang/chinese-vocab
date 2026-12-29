#!/usr/bin/env python3
"""
KOReader Chinese Vocab Pipeline

Reads KOReader's vocabulary_builder.sqlite3, computes:
- Official CC-CEDICT dictionary definitions (exact match + component fallback)
- Real-world Chinese word & character frequency (wordfreq Zipf scale)
- Tone-marked and tone-numbered pinyin (pypinyin + polyphone overrides)
- Shared-character morpheme clusters (separating productive content morphemes vs function chars)
- Semantic / near-synonym clusters + LLM contextual explanations & contrast notes (merged from enrichments.json)
- Composite priority score (0-100), Priority Tier (1-4), and cluster-aware study order

Outputs:
- data/vocab_data.json
- web/public/vocab_data.json (if web/ exists)
"""

from __future__ import annotations

import gzip
import json
import re
import sqlite3
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pypinyin
import wordfreq

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "vocabulary_builder.sqlite3"
CEDICT_PATH = ROOT / "data" / "cedict_ts.u8"
CEDICT_URL = "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"
ENRICHMENTS_PATH = ROOT / "pipeline" / "enrichments.json"
CLUSTERS_META_PATH = ROOT / "pipeline" / "clusters_meta.json"
OUT_PATH = ROOT / "data" / "vocab_data.json"
WEB_PUBLIC_OUT = ROOT / "web" / "public" / "vocab_data.json"

# High-frequency structural/function characters that appear in many words
# without forming a meaningful semantic family on their own.
FUNCTION_CHARS = {
    "不", "一", "有", "无", "以", "之", "的", "了", "在", "和", "与",
    "大", "小", "上", "下", "中", "人", "个", "子", "者", "所", "然",
    "于", "为", "得", "地", "着", "过", "自", "可", "能", "如", "此",
}

TONE_MARKS = {
    "a": "āáǎàa",
    "e": "ēéěèe",
    "i": "īíǐìi",
    "o": "ōóǒòo",
    "u": "ūúǔùu",
    "ü": "ǖǘǚǜü",
}

CEDICT_LINE_RE = re.compile(r"^(\S+)\s+(\S+)\s+\[([^\]]+)\]\s+/(.+)/\s*$")
CEDICT_REF_RE = re.compile(r"([\u4e00-\u9fff]+)\|([\u4e00-\u9fff]+)\[([^\]]+)\]")
CEDICT_SIMP_REF_RE = re.compile(r"([\u4e00-\u9fff]+)\[([^\]]+)\]")


def tone3_to_marked(syllable: str) -> tuple[str, int]:
    """Convert numbered pinyin like 'sha1' or 'lv4' to ('shā', 1)."""
    s = syllable.strip().lower().replace("u:", "ü").replace("v", "ü")
    if not s:
        return ("", 5)
    if s[-1].isdigit():
        tone = int(s[-1])
        base = s[:-1]
    else:
        tone = 5
        base = s
    if tone < 1 or tone > 5:
        tone = 5
    if tone == 5:
        return (base, 5)

    idx = -1
    if "a" in base:
        idx = base.index("a")
    elif "e" in base:
        idx = base.index("e")
    elif "ou" in base:
        idx = base.index("o")
    else:
        for i in range(len(base) - 1, -1, -1):
            if base[i] in TONE_MARKS:
                idx = i
                break

    if idx >= 0:
        ch = base[idx]
        marked = base[:idx] + TONE_MARKS[ch][tone - 1] + base[idx + 1 :]
        return (marked, tone)
    return (base, tone)


def convert_pinyin_phrase(numbered_phrase: str) -> str:
    """Convert a space-separated numbered pinyin string like 'bo2 mo2' to 'bó mó'."""
    out = []
    for tok in numbered_phrase.strip().split():
        # Preserve non-pinyin tokens (e.g. 'r5' or single Latin letters)
        if re.fullmatch(r"[A-Za-z:vü]+[1-5]?", tok):
            marked, _ = tone3_to_marked(tok)
            out.append(marked)
        else:
            out.append(tok)
    return " ".join(out)


def clean_cedict_gloss(gloss: str) -> str:
    """Convert CC-CEDICT inline cross-references (Trad|Simp[py]) into clean Simplified (pīnyīn)."""
    def repl_pair(m: re.Match[str]) -> str:
        _trad, simp, py = m.groups()
        return f"{simp} ({convert_pinyin_phrase(py)})"

    def repl_single(m: re.Match[str]) -> str:
        word, py = m.groups()
        return f"{word} ({convert_pinyin_phrase(py)})"

    cleaned = CEDICT_REF_RE.sub(repl_pair, gloss)
    cleaned = CEDICT_SIMP_REF_RE.sub(repl_single, cleaned)
    return cleaned.strip()


def load_cedict() -> dict[str, list[dict[str, Any]]]:
    """Load CC-CEDICT indexed by Simplified headword. Auto-downloads if absent."""
    if not CEDICT_PATH.exists():
        CEDICT_PATH.parent.mkdir(parents=True, exist_ok=True)
        print(f"Downloading CC-CEDICT from {CEDICT_URL}...")
        with urllib.request.urlopen(CEDICT_URL, timeout=60) as resp:
            raw = gzip.decompress(resp.read())
        CEDICT_PATH.write_bytes(raw)

    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with CEDICT_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            if not line or line.startswith("#"):
                continue
            m = CEDICT_LINE_RE.match(line)
            if not m:
                continue
            trad, simp, py_raw, defs_raw = m.groups()
            raw_glosses = [g.strip() for g in defs_raw.split("/") if g.strip()]

            definitions: list[str] = []
            classifiers: list[str] = []
            for g in raw_glosses:
                if g.startswith("CL:"):
                    cl_body = g[3:]
                    for part in cl_body.split(","):
                        classifiers.append(clean_cedict_gloss(part))
                else:
                    definitions.append(clean_cedict_gloss(g))

            # Skip pure surname-only entries when another entry exists later (we filter during lookup)
            is_surname = bool(definitions) and all(
                d.lower().startswith("surname ") for d in definitions
            )
            index[simp].append(
                {
                    "headword": simp,
                    "traditional": trad if trad != simp else None,
                    "pinyin": convert_pinyin_phrase(py_raw),
                    "pinyinRaw": py_raw,
                    "definitions": definitions,
                    "classifiers": classifiers,
                    "isSurname": is_surname,
                }
            )
    return index


def lookup_dictionary(
    word: str,
    target_pinyin: str,
    cedict: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Return structured CC-CEDICT dictionary definitions for a word, with component fallback."""
    entries = cedict.get(word, [])
    if entries:
        # Filter out pure surname entries if non-surname entries exist
        non_surname = [e for e in entries if not e["isSurname"]]
        chosen = non_surname if non_surname else entries

        # Sort so entry matching the contextual pinyin appears first
        norm_target = target_pinyin.lower().replace(" ", "")
        chosen_sorted = sorted(
            chosen,
            key=lambda e: (
                0 if e["pinyin"].lower().replace(" ", "") == norm_target else 1,
                -len(e["definitions"]),
            ),
        )
        return {
            "source": "CC-CEDICT",
            "exactMatch": True,
            "entries": [
                {
                    "headword": e["headword"],
                    "traditional": e["traditional"],
                    "pinyin": e["pinyin"],
                    "definitions": e["definitions"][:6],
                    "classifiers": e["classifiers"],
                }
                for e in chosen_sorted[:3]
            ],
        }

    # Fallback: decompose into sub-words (e.g., 黎曼 + 猜想, 降 + 至)
    sub_entries: list[dict[str, Any]] = []
    i = 0
    while i < len(word):
        matched = False
        for length in range(len(word) - i, 0, -1):
            sub = word[i : i + length]
            if sub in cedict:
                non_surname = [e for e in cedict[sub] if not e["isSurname"]]
                e = (non_surname or cedict[sub])[0]
                sub_entries.append(
                    {
                        "headword": sub,
                        "traditional": e["traditional"],
                        "pinyin": e["pinyin"],
                        "definitions": e["definitions"][:3],
                        "classifiers": e["classifiers"],
                    }
                )
                i += length
                matched = True
                break
        if not matched:
            i += 1

    return {
        "source": "CC-CEDICT",
        "exactMatch": False,
        "entries": sub_entries,
    }


def get_pinyin_data(word: str, override: str | None = None) -> dict[str, Any]:
    """Return tone-marked string and per-syllable {text, tone} array."""
    syllables: list[dict[str, Any]] = []
    if override:
        parts = [p for p in re.split(r"\s+", override.strip()) if p]
        for p in parts:
            marked, tone = tone3_to_marked(p)
            syllables.append({"text": marked, "tone": tone})
    else:
        raw = pypinyin.pinyin(word, style=pypinyin.Style.TONE3, neutral_tone_with_five=True)
        for item in raw:
            p = item[0]
            marked, tone = tone3_to_marked(p)
            syllables.append({"text": marked, "tone": tone})

    return {
        "pinyin": " ".join(s["text"] for s in syllables),
        "syllables": syllables,
    }


def extract_cjk_chars(text: str) -> list[str]:
    return [c for c in text if "\u4e00" <= c <= "\u9fff"]


def clean_context(prev_ctx: str, word: str, next_ctx: str) -> dict[str, str]:
    """Trim surrounding KOReader context cleanly to sentence boundaries where possible."""
    prev_clean = re.sub(r"\s+", " ", (prev_ctx or "")).strip()
    next_clean = re.sub(r"\s+", " ", (next_ctx or "")).strip()

    if len(prev_clean) > 48:
        m = list(re.finditer(r"[。！？!?]", prev_clean[:-12]))
        if m:
            prev_clean = prev_clean[m[-1].end() :].strip()
    if len(next_clean) > 52:
        m = re.search(r"[。！？!?]", next_clean[8:])
        if m:
            next_clean = next_clean[: 8 + m.end()].strip()

    return {
        "prev": prev_clean,
        "next": next_clean,
        "full": f"{prev_clean}{word}{next_clean}",
    }


def compute_priority(
    word: str,
    zipf: float,
    char_zipf: float,
    hsk: int,
    usefulness: int,
    register: str,
    shared_morpheme_links: int,
) -> tuple[float, int, dict[str, float]]:
    effective_zipf = zipf
    if len(word) >= 4 and zipf < 2.6 and (register == "idiom" or usefulness >= 3):
        effective_zipf = max(zipf, min(3.7, char_zipf * 0.72))
    elif zipf == 0.0 and char_zipf > 0:
        effective_zipf = min(2.5, char_zipf * 0.5)

    freq_comp = max(0.0, min(45.0, (effective_zipf - 1.2) / (5.2 - 1.2) * 45.0))

    hsk_map = {1: 24, 2: 24, 3: 23, 4: 21, 5: 19, 6: 16, 7: 12, 8: 9, 9: 6, 0: 2}
    hsk_pts = hsk_map.get(hsk, 8)
    use_pts = max(0, min(5, usefulness)) * 3.6
    utility_comp = min(42.0, hsk_pts + use_pts)

    morpheme_comp = min(13.0, shared_morpheme_links * 3.25)

    total = round(min(100.0, freq_comp + utility_comp + morpheme_comp), 1)

    if total >= 74:
        tier = 1
    elif total >= 58:
        tier = 2
    elif total >= 42:
        tier = 3
    else:
        tier = 4

    breakdown = {
        "frequency": round(freq_comp, 1),
        "utility": round(utility_comp, 1),
        "morphemeLeverage": round(morpheme_comp, 1),
    }
    return total, tier, breakdown


def main() -> None:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Missing SQLite database at {DB_PATH}")

    cedict = load_cedict()

    enrichments: dict[str, Any] = {}
    if ENRICHMENTS_PATH.exists():
        enrichments = json.loads(ENRICHMENTS_PATH.read_text(encoding="utf-8"))

    clusters_meta: list[dict[str, Any]] = []
    if CLUSTERS_META_PATH.exists():
        clusters_meta = json.loads(CLUSTERS_META_PATH.read_text(encoding="utf-8"))
    valid_cluster_ids = {c["id"] for c in clusters_meta}

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    rows = cur.execute(
        """
        SELECT v.word, t.name, v.create_time, v.review_time, v.due_time,
               v.review_count, v.streak_count, v.prev_context, v.next_context
        FROM vocabulary v
        LEFT JOIN title t ON v.title_id = t.id
        ORDER BY v.create_time ASC
        """
    ).fetchall()
    conn.close()

    all_words_set = {r[0] for r in rows}

    char_to_words: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        w = r[0]
        for ch in dict.fromkeys(extract_cjk_chars(w)):
            char_to_words[ch].append(w)

    morpheme_clusters_raw: dict[str, list[str]] = {
        ch: ws for ch, ws in char_to_words.items() if len(ws) >= 2
    }

    words_out: list[dict[str, Any]] = []
    missing_enrichments: list[str] = []
    cedict_exact_count = 0

    for idx, r in enumerate(rows, 1):
        word, book, create_time, review_time, due_time, review_count, streak_count, prev_ctx, next_ctx = r
        enr = enrichments.get(word)
        if not enr:
            missing_enrichments.append(word)
            enr = {}

        zipf = round(wordfreq.zipf_frequency(word, "zh"), 2)
        chars = extract_cjk_chars(word)
        char_zipf = (
            round(sum(wordfreq.zipf_frequency(c, "zh") for c in chars) / len(chars), 2)
            if chars
            else 0.0
        )

        shared_content_chars = [
            ch for ch in dict.fromkeys(chars)
            if ch in morpheme_clusters_raw and ch not in FUNCTION_CHARS
        ]
        shared_all_chars = [
            ch for ch in dict.fromkeys(chars) if ch in morpheme_clusters_raw
        ]
        peer_words = set()
        for ch in shared_content_chars:
            for peer in morpheme_clusters_raw[ch]:
                if peer != word:
                    peer_words.add(peer)

        hsk = int(enr.get("hsk", 0) or 0)
        usefulness = int(enr.get("usefulness", 3) or 3)
        register = enr.get("register", "general")
        cluster_id = enr.get("clusterId", "nature-science")
        if cluster_id not in valid_cluster_ids and clusters_meta:
            cluster_id = clusters_meta[0]["id"]

        priority_score, tier, breakdown = compute_priority(
            word=word,
            zipf=zipf,
            char_zipf=char_zipf,
            hsk=hsk,
            usefulness=usefulness,
            register=register,
            shared_morpheme_links=len(peer_words),
        )

        pinyin_info = get_pinyin_data(word, enr.get("pinyinOverride"))
        dict_info = lookup_dictionary(word, pinyin_info["pinyin"], cedict)
        if dict_info["exactMatch"]:
            cedict_exact_count += 1

        ctx = clean_context(prev_ctx, word, next_ctx)
        contrast_words = [
            cw for cw in (enr.get("contrastWords") or []) if cw in all_words_set and cw != word
        ]

        words_out.append(
            {
                "id": word,
                "seq": idx,
                "word": word,
                "pinyin": pinyin_info["pinyin"],
                "syllables": pinyin_info["syllables"],
                "pos": enr.get("pos", ""),
                "dictionary": dict_info,
                "meaning": enr.get("meaning", ""),
                "contextMeaning": enr.get("contextMeaning", ""),
                "usageNote": enr.get("usageNote", ""),
                "fullExpression": enr.get("fullExpression"),
                "hsk": hsk,
                "usefulness": usefulness,
                "register": register,
                "zipf": zipf,
                "charZipf": char_zipf,
                "priorityScore": priority_score,
                "priorityTier": tier,
                "scoreBreakdown": breakdown,
                "clusterId": cluster_id,
                "contrastWords": contrast_words,
                "contrastNote": enr.get("contrastNote", ""),
                "morphemes": shared_content_chars,
                "allSharedMorphemes": shared_all_chars,
                "morphemePeers": sorted(peer_words),
                "book": book or "Unknown",
                "context": ctx,
                "koreader": {
                    "createTime": create_time,
                    "reviewTime": review_time,
                    "dueTime": due_time,
                    "reviewCount": review_count,
                    "streakCount": streak_count,
                },
            }
        )

    words_by_tier_cluster: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for w in words_out:
        words_by_tier_cluster[(w["priorityTier"], w["clusterId"])].append(w)

    ordered_ids: list[str] = []
    for tier in (1, 2, 3, 4):
        tier_clusters = [
            (cid, ws)
            for (t, cid), ws in words_by_tier_cluster.items()
            if t == tier
        ]
        tier_clusters.sort(
            key=lambda x: (
                -sum(item["priorityScore"] for item in x[1]) / len(x[1]),
                -len(x[1]),
            )
        )
        for cid, ws in tier_clusters:
            ws.sort(key=lambda item: (-item["priorityScore"], -item["zipf"], item["word"]))
            for item in ws:
                ordered_ids.append(item["id"])

    order_rank = {wid: i + 1 for i, wid in enumerate(ordered_ids)}
    for w in words_out:
        w["studyOrder"] = order_rank[w["id"]]

    words_out.sort(key=lambda w: (-w["priorityScore"], -w["zipf"], w["word"]))
    for rank, w in enumerate(words_out, 1):
        w["priorityRank"] = rank

    words_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for w in words_out:
        words_by_cluster[w["clusterId"]].append(w)

    semantic_clusters_out = []
    for c in clusters_meta:
        c_words = sorted(
            words_by_cluster.get(c["id"], []),
            key=lambda w: (-w["priorityScore"], -w["zipf"]),
        )
        avg_prio = (
            round(sum(w["priorityScore"] for w in c_words) / len(c_words), 1)
            if c_words
            else 0.0
        )
        tier1_count = sum(1 for w in c_words if w["priorityTier"] == 1)
        semantic_clusters_out.append(
            {
                "id": c["id"],
                "name": c["name"],
                "zhName": c["zhName"],
                "summary": c["summary"],
                "wordCount": len(c_words),
                "avgPriority": avg_prio,
                "tier1Count": tier1_count,
                "words": [w["id"] for w in c_words],
                "contrastGuides": c.get("contrastGuides", []),
            }
        )
    semantic_clusters_out.sort(key=lambda c: (-c["avgPriority"], -c["wordCount"]))

    word_lookup = {w["id"]: w for w in words_out}
    morpheme_clusters_out = []
    for ch, ws in morpheme_clusters_raw.items():
        sorted_ws = sorted(ws, key=lambda wid: -word_lookup[wid]["priorityScore"])
        avg_prio = round(
            sum(word_lookup[wid]["priorityScore"] for wid in sorted_ws) / len(sorted_ws),
            1,
        )
        morpheme_clusters_out.append(
            {
                "char": ch,
                "pinyin": get_pinyin_data(ch)["pinyin"],
                "charZipf": round(wordfreq.zipf_frequency(ch, "zh"), 2),
                "isFunctionChar": ch in FUNCTION_CHARS,
                "wordCount": len(sorted_ws),
                "avgPriority": avg_prio,
                "words": sorted_ws,
            }
        )
    morpheme_clusters_out.sort(
        key=lambda m: (m["isFunctionChar"], -m["wordCount"], -m["avgPriority"])
    )

    book_counts: dict[str, int] = defaultdict(int)
    for w in words_out:
        book_counts[w["book"]] += 1
    books_out = [
        {"name": name, "count": cnt}
        for name, cnt in sorted(book_counts.items(), key=lambda x: -x[1])
    ]

    tier_counts = {
        str(t): sum(1 for w in words_out if w["priorityTier"] == t)
        for t in (1, 2, 3, 4)
    }

    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "sourceDb": DB_PATH.name,
        "stats": {
            "totalWords": len(words_out),
            "enrichedWords": len(words_out) - len(missing_enrichments),
            "cedictExactMatches": cedict_exact_count,
            "semanticClusterCount": len(semantic_clusters_out),
            "contentMorphemeCount": sum(
                1 for m in morpheme_clusters_out if not m["isFunctionChar"]
            ),
            "tierCounts": tier_counts,
            "koreaderReviewed": sum(
                1 for w in words_out if w["koreader"]["reviewCount"] > 0
            ),
        },
        "tiers": [
            {
                "tier": 1,
                "label": "Core Everyday",
                "zhLabel": "核心高频",
                "description": "Most frequent, high-utility words across news, tech, and daily reading. Master these first.",
            },
            {
                "tier": 2,
                "label": "High-Value Fluency",
                "zhLabel": "进阶实用",
                "description": "Productive intermediate-advanced vocabulary and common idioms that unlock fluent reading.",
            },
            {
                "tier": 3,
                "label": "Literary & Expressive",
                "zhLabel": "书面与文学",
                "description": "Rich descriptive vocabulary, formal prose, and vivid idioms.",
            },
            {
                "tier": 4,
                "label": "Specialized & Rare",
                "zhLabel": "专业与罕见",
                "description": "Genre-specific (nautical, hard sci-fi, cryptography) or rare proper nouns. Study last.",
            },
        ],
        "books": books_out,
        "semanticClusters": semantic_clusters_out,
        "morphemeClusters": morpheme_clusters_out,
        "words": words_out,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    OUT_PATH.write_text(text, encoding="utf-8")
    if WEB_PUBLIC_OUT.parent.exists():
        WEB_PUBLIC_OUT.write_text(text, encoding="utf-8")

    print(f"Processed {len(words_out)} words -> {OUT_PATH}")
    print(f"  CC-CEDICT exact matches: {cedict_exact_count} / {len(words_out)}")
    print(f"  LLM enriched: {payload['stats']['enrichedWords']} / {len(words_out)}")
    print(f"  Tiers: {tier_counts}")
    if missing_enrichments:
        print(f"  Missing enrichments ({len(missing_enrichments)}): {missing_enrichments[:10]}")


if __name__ == "__main__":
    main()
