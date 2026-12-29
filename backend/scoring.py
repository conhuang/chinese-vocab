"""Deterministic dictionary, pinyin, OpenCC normalization, priority scoring, and dataset builder.

Reuses the Phase 1 `pipeline/process_vocab.py` priority formula and CC-CEDICT parser
so migrated words match Phase 1 scores within ±0.1 while supporting multi-context
encounters, OpenCC `tw2s` normalization, and live SQLite recomputation.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sqlite3
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiosqlite
import pypinyin
import wordfreq
from opencc import OpenCC

from backend.config import get_settings
from backend.db import get_dataset_version

CEDICT_URL = "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"

FUNCTION_CHARS: frozenset[str] = frozenset({
    "不", "一", "有", "无", "以", "之", "的", "了", "在", "和", "与",
    "大", "小", "上", "下", "中", "人", "个", "子", "者", "所", "然",
    "于", "为", "得", "地", "着", "过", "自", "可", "能", "如", "此",
})

TONE_MARKS: dict[str, str] = {
    "a": "āáǎàa",
    "e": "ēéěèe",
    "i": "īíǐìi",
    "o": "ōóǒòo",
    "u": "ūúǔùu",
    "ü": "ǖǘǚǜü",
}

TIERS_META: list[dict[str, Any]] = [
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
]

CEDICT_LINE_RE = re.compile(r"^(\S+)\s+(\S+)\s+\[([^\]]+)\]\s+/(.+)/\s*$")
CEDICT_REF_RE = re.compile(r"([\u4e00-\u9fff]+)\|([\u4e00-\u9fff]+)\[([^\]]+)\]")
CEDICT_SIMP_REF_RE = re.compile(r"([\u4e00-\u9fff]+)\[([^\]]+)\]")

_STRIP_PUNCT_CHARS = " \t\r\n《》「」『』【】（）()[]{}“”\"'‘’.,!?;:，。！？；：、·…—"
_TRACKING_PARAMS = frozenset({"fbclid", "si", "feature", "gclid", "igshid"})

_opencc_tw2s: OpenCC | None = None
_cedict_cache: dict[str, list[dict[str, Any]]] | None = None
_cedict_trad_map: dict[str, str] | None = None
_cedict_entry_count: int = 0
_cedict_loaded_path: Path | None = None


def _get_opencc() -> OpenCC:
    global _opencc_tw2s
    if _opencc_tw2s is None:
        _opencc_tw2s = OpenCC("tw2s")
    return _opencc_tw2s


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


def load_cedict(cedict_path: Path | None = None, *, force_reload: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Load CC-CEDICT into memory indexed by Simplified headword (and build trad->simp map)."""
    global _cedict_cache, _cedict_trad_map, _cedict_entry_count, _cedict_loaded_path

    path = cedict_path if cedict_path is not None else get_settings().cedict_path
    if _cedict_cache is not None and not force_reload and _cedict_loaded_path == path:
        return _cedict_cache

    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(CEDICT_URL, timeout=60) as resp:
            raw = gzip.decompress(resp.read())
        path.write_bytes(raw)

    index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    trad_map: dict[str, str] = {}
    entry_count = 0

    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line or line.startswith("#"):
                continue
            m = CEDICT_LINE_RE.match(line)
            if not m:
                continue
            entry_count += 1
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
            if trad != simp and trad not in trad_map:
                trad_map[trad] = simp

    _cedict_cache = dict(index)
    _cedict_trad_map = trad_map
    _cedict_entry_count = entry_count
    _cedict_loaded_path = path
    return _cedict_cache


def get_cedict_entry_count() -> int:
    """Return total CC-CEDICT entries loaded in memory (loads if not yet loaded)."""
    load_cedict()
    return _cedict_entry_count


def normalize_text(text: str) -> str:
    """Convert Traditional Chinese text to Simplified via OpenCC `tw2s`."""
    if not text:
        return ""
    return _get_opencc().convert(text)


def normalize_word(raw_word: str) -> str:
    """Strip surrounding punctuation/whitespace and normalize to canonical Simplified headword."""
    cleaned = (raw_word or "").strip().strip(_STRIP_PUNCT_CHARS)
    if not cleaned:
        return ""
    cedict = load_cedict()
    converted = _get_opencc().convert(cleaned)
    # Cross-check CC-CEDICT trad->simp index for compound headwords
    if converted not in cedict and _cedict_trad_map and cleaned in _cedict_trad_map:
        return _cedict_trad_map[cleaned]
    return converted


def extract_cjk_chars(text: str) -> list[str]:
    return [c for c in text if "\u4e00" <= c <= "\u9fff"]


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def canonicalize_url(url: str | None) -> str:
    """Strip tracking query parameters and fragments from a URL for stable dedup hashing."""
    if not url:
        return ""
    parts = urlsplit(url.strip())
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(kept), ""))


def compute_dedup_hash(
    source_type: str,
    word_id: str,
    source_title: str,
    full_context: str,
    *,
    source_url: str | None = None,
    video_id: str | None = None,
    video_timestamp_sec: int | None = None,
) -> str:
    """Compute SHA-256 encounter deduplication hash per SPEC §4.2."""
    norm_ctx = normalize_ws(full_context)
    if source_type == "kobo":
        raw = f"kobo|{word_id}|{source_title.strip()}|{norm_ctx}"
    elif source_type == "video":
        bucket = (video_timestamp_sec or 0) // 5
        raw = f"video|{word_id}|youtube|{video_id or ''}|{bucket}"
    else:
        canon_url = canonicalize_url(source_url)
        identity = canon_url or source_title.strip()
        raw = f"{source_type}|{word_id}|{identity}|{norm_ctx}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def lookup_dictionary(
    word: str,
    target_pinyin: str,
    cedict: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Return structured CC-CEDICT dictionary definitions for a word, with component fallback."""
    if cedict is None:
        cedict = load_cedict()

    entries = cedict.get(word, [])
    if entries:
        non_surname = [e for e in entries if not e["isSurname"]]
        chosen = non_surname if non_surname else entries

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

    # Fallback: greedy longest-match sub-word decomposition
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
    """Return tone-marked string and per-syllable `{text, tone}` list."""
    syllables: list[dict[str, Any]] = []
    if override and override.strip():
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


def clean_context(prev_ctx: str, word: str, next_ctx: str) -> dict[str, str]:
    """Trim surrounding context cleanly to sentence boundaries where possible."""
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


def compute_word_zipf(word: str) -> tuple[float, float]:
    """Return `(word_zipf, mean_char_zipf)` rounded to 2 decimal places."""
    zipf = round(wordfreq.zipf_frequency(word, "zh"), 2)
    chars = extract_cjk_chars(word)
    char_zipf = (
        round(sum(wordfreq.zipf_frequency(c, "zh") for c in chars) / len(chars), 2)
        if chars
        else 0.0
    )
    return zipf, char_zipf


def compute_priority(
    word: str,
    zipf: float,
    char_zipf: float,
    hsk: int,
    usefulness: int,
    register: str,
    shared_morpheme_links: int,
) -> tuple[float, int, dict[str, float]]:
    """Compute composite 0–100 priority score, tier (1–4), and score breakdown."""
    effective_zipf = zipf
    if len(word) >= 4 and zipf < 2.6 and (register == "idiom" or usefulness >= 3):
        effective_zipf = max(zipf, min(3.7, char_zipf * 0.72))
    elif hsk == 0 and register == "spoken" and usefulness >= 4 and zipf < 2.6 and char_zipf > 0:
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


def compute_provisional_word_fields(
    word: str,
    pinyin_override: str | None = None,
) -> dict[str, Any]:
    """Compute immediate deterministic fields for a newly captured pending word (<150ms)."""
    pinyin_info = get_pinyin_data(word, pinyin_override)
    dict_info = lookup_dictionary(word, pinyin_info["pinyin"])
    zipf, char_zipf = compute_word_zipf(word)
    score, tier, breakdown = compute_priority(
        word=word,
        zipf=zipf,
        char_zipf=char_zipf,
        hsk=0,
        usefulness=3,
        register="general",
        shared_morpheme_links=0,
    )
    return {
        "pinyin": pinyin_info["pinyin"],
        "syllables": pinyin_info["syllables"],
        "syllables_json": json.dumps(pinyin_info["syllables"], ensure_ascii=False),
        "dictionary": dict_info,
        "dictionary_json": json.dumps(dict_info, ensure_ascii=False),
        "zipf": zipf,
        "char_zipf": char_zipf,
        "priority_score": score,
        "priority_tier": tier,
        "score_breakdown_json": json.dumps(breakdown, ensure_ascii=False),
    }


def _compute_rankings_for_rows(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """Pure computation returning SQL update tuples for `words` rankings."""
    char_to_words: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        w = r["word"]
        for ch in dict.fromkeys(extract_cjk_chars(w)):
            char_to_words[ch].append(w)

    morpheme_clusters_raw = {ch: ws for ch, ws in char_to_words.items() if len(ws) >= 2}

    scored: list[dict[str, Any]] = []
    for r in rows:
        w = r["word"]
        chars = extract_cjk_chars(w)
        shared_content_chars = [
            ch for ch in dict.fromkeys(chars)
            if ch in morpheme_clusters_raw and ch not in FUNCTION_CHARS
        ]
        peer_words: set[str] = set()
        for ch in shared_content_chars:
            for peer in morpheme_clusters_raw[ch]:
                if peer != w:
                    peer_words.add(peer)

        score, tier, breakdown = compute_priority(
            word=w,
            zipf=float(r["zipf"]),
            char_zipf=float(r["char_zipf"]),
            hsk=int(r["hsk"] or 0),
            usefulness=int(r["usefulness"] if r["usefulness"] is not None else 3),
            register=str(r["register"] or "general"),
            shared_morpheme_links=len(peer_words),
        )
        scored.append(
            {
                "id": r["id"],
                "word": w,
                "zipf": float(r["zipf"]),
                "cluster_id": r["cluster_id"] or "__unclustered__",
                "priority_score": score,
                "priority_tier": tier,
                "score_breakdown_json": json.dumps(breakdown, ensure_ascii=False),
            }
        )

    words_by_tier_cluster: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for item in scored:
        words_by_tier_cluster[(item["priority_tier"], item["cluster_id"])].append(item)

    ordered_ids: list[str] = []
    for tier in (1, 2, 3, 4):
        tier_clusters = [
            (cid, ws)
            for (t, cid), ws in words_by_tier_cluster.items()
            if t == tier
        ]
        tier_clusters.sort(
            key=lambda x: (
                -sum(item["priority_score"] for item in x[1]) / len(x[1]),
                -len(x[1]),
                x[0],
            )
        )
        for _cid, ws in tier_clusters:
            ws.sort(key=lambda item: (-item["priority_score"], -item["zipf"], item["word"]))
            for item in ws:
                ordered_ids.append(item["id"])

    study_order_map = {wid: i + 1 for i, wid in enumerate(ordered_ids)}

    scored.sort(key=lambda item: (-item["priority_score"], -item["zipf"], item["word"]))
    updates: list[tuple[Any, ...]] = []
    for rank, item in enumerate(scored, 1):
        updates.append(
            (
                item["priority_score"],
                item["priority_tier"],
                item["score_breakdown_json"],
                rank,
                study_order_map[item["id"]],
                item["id"],
            )
        )
    return updates


async def recompute_all_rankings(conn: aiosqlite.Connection) -> int:
    """Recompute priority_score, priority_tier, priority_rank, study_order for all active words.

    MUST be called inside the caller's `write_transaction(conn)`.
    """
    cur = await conn.execute(
        "SELECT id, word, zipf, char_zipf, hsk, usefulness, register, cluster_id "
        "FROM words WHERE archived = 0"
    )
    rows = [dict(r) for r in await cur.fetchall()]
    if not rows:
        return 0
    updates = _compute_rankings_for_rows(rows)
    await conn.executemany(
        "UPDATE words "
        "SET priority_score = ?, priority_tier = ?, score_breakdown_json = ?, "
        "    priority_rank = ?, study_order = ? "
        "WHERE id = ?",
        updates,
    )
    return len(updates)


def recompute_all_rankings_sync(conn: sqlite3.Connection) -> int:
    """Synchronous equivalent of `recompute_all_rankings` for CLI scripts."""
    cur = conn.execute(
        "SELECT id, word, zipf, char_zipf, hsk, usefulness, register, cluster_id "
        "FROM words WHERE archived = 0"
    )
    rows = [dict(r) for r in cur.fetchall()]
    if not rows:
        return 0
    updates = _compute_rankings_for_rows(rows)
    conn.executemany(
        "UPDATE words "
        "SET priority_score = ?, priority_tier = ?, score_breakdown_json = ?, "
        "    priority_rank = ?, study_order = ? "
        "WHERE id = ?",
        updates,
    )
    return len(updates)


def _select_primary_context(
    contexts: list[dict[str, Any]], preferred_id: int | None
) -> dict[str, Any] | None:
    """Deterministic primary context resolution matching SPEC §4.2."""
    if not contexts:
        return None
    if preferred_id is not None:
        for ctx in contexts:
            if ctx["id"] == preferred_id:
                return ctx
    # Oldest non-empty context
    non_empty = [c for c in contexts if (c["full_context"] or "").strip()]
    if non_empty:
        return min(non_empty, key=lambda c: (c["captured_at"], c["id"]))
    # Else newest remaining context
    return max(contexts, key=lambda c: (c["captured_at"], c["id"]))


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


async def build_dataset_payload(conn: aiosqlite.Connection) -> dict[str, Any]:
    """Compile the full `VocabDataset` payload from SQLite (SPEC §5.1)."""
    dataset_version = await get_dataset_version(conn)

    w_cur = await conn.execute(
        "SELECT * FROM words WHERE archived = 0 "
        "ORDER BY priority_rank ASC, priority_score DESC, zipf DESC, word ASC"
    )
    word_rows = [dict(r) for r in await w_cur.fetchall()]

    c_cur = await conn.execute(
        "SELECT * FROM word_contexts ORDER BY captured_at DESC, id DESC"
    )
    context_rows = [dict(r) for r in await c_cur.fetchall()]

    sc_cur = await conn.execute(
        "SELECT * FROM semantic_clusters WHERE is_active = 1"
    )
    cluster_rows = [dict(r) for r in await sc_cur.fetchall()]

    active_word_ids = {w["id"] for w in word_rows}

    contexts_by_word: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ctx in context_rows:
        if ctx["word_id"] in active_word_ids:
            contexts_by_word[ctx["word_id"]].append(ctx)

    # Deterministic morpheme clusters across all active words
    char_to_words: dict[str, list[str]] = defaultdict(list)
    for w in word_rows:
        wid = w["id"]
        for ch in dict.fromkeys(extract_cjk_chars(wid)):
            char_to_words[ch].append(wid)
    morpheme_clusters_raw = {ch: ws for ch, ws in char_to_words.items() if len(ws) >= 2}

    words_out: list[dict[str, Any]] = []
    cedict_exact_count = 0
    enriched_count = 0
    pending_count = 0
    failed_count = 0
    koreader_reviewed = 0

    book_counts: dict[str, int] = defaultdict(int)
    source_counts: dict[tuple[str, str], int] = defaultdict(int)

    for w in word_rows:
        wid = w["id"]
        word_ctxs = contexts_by_word.get(wid, [])
        primary_ctx = _select_primary_context(word_ctxs, w["primary_context_id"])

        # Order contexts: primary first, then newest first
        ordered_ctxs: list[dict[str, Any]] = []
        if primary_ctx is not None:
            ordered_ctxs.append(primary_ctx)
            for c in word_ctxs:
                if c["id"] != primary_ctx["id"]:
                    ordered_ctxs.append(c)

        word_pinyin = w["pinyin"] or ""
        word_syllables = _safe_json_loads(w["syllables_json"], [])
        dict_info = _safe_json_loads(
            w["dictionary_json"],
            {"source": "CC-CEDICT", "exactMatch": False, "entries": []},
        )
        if dict_info.get("exactMatch"):
            cedict_exact_count += 1

        status = w["enrichment_status"]
        if status == "ready":
            enriched_count += 1
        elif status in ("pending", "enriching"):
            pending_count += 1
        elif status == "failed":
            failed_count += 1

        encounters_out: list[dict[str, Any]] = []
        source_types_seen: list[str] = []
        latest_kobo_ctx: dict[str, Any] | None = None

        for c in ordered_ctxs:
            st = c["source_type"]
            if st not in source_types_seen:
                source_types_seen.append(st)
            if st == "kobo" and (
                latest_kobo_ctx is None or c["captured_at"] > latest_kobo_ctx["captured_at"]
            ):
                latest_kobo_ctx = c

            # Encounter-specific polyphone reading or inherited word pinyin
            if c["pinyin_override"]:
                c_py_data = get_pinyin_data(wid, c["pinyin_override"])
                c_pinyin = c_py_data["pinyin"]
                c_syllables = (
                    _safe_json_loads(c["syllables_json"], None) or c_py_data["syllables"]
                )
            else:
                c_pinyin = word_pinyin
                c_syllables = word_syllables

            encounters_out.append(
                {
                    "id": int(c["id"]),
                    "sourceType": st,
                    "sourceTitle": c["source_title"],
                    "sourceAuthor": c["source_author"],
                    "sourceUrl": c["source_url"],
                    "prev": c["prev_context"] or "",
                    "matchedText": c["matched_text"] or wid,
                    "next": c["next_context"] or "",
                    "full": c["full_context"] or "",
                    "contextMeaning": c["context_meaning"] or w["context_meaning"] or "",
                    "pinyin": c_pinyin,
                    "syllables": c_syllables,
                    "contextEnrichmentStatus": c["context_enrichment_status"],
                    "videoPlatform": c["video_platform"],
                    "videoTimestampSec": c["video_timestamp_sec"],
                    "captionSource": c["caption_source"],
                    "capturedAt": int(c["captured_at"]),
                }
            )

        # Track source counts once per (source_type, source_title) per word
        seen_source_pairs: set[tuple[str, str]] = set()
        for c in ordered_ctxs:
            pair = (c["source_type"], c["source_title"])
            if pair not in seen_source_pairs:
                seen_source_pairs.add(pair)
                source_counts[pair] += 1

        primary_book = primary_ctx["source_title"] if primary_ctx else "Unknown"
        book_counts[primary_book] += 1

        if primary_ctx:
            legacy_ctx = {
                "prev": primary_ctx["prev_context"] or "",
                "next": primary_ctx["next_context"] or "",
                "full": primary_ctx["full_context"] or "",
            }
        else:
            legacy_ctx = {"prev": "", "next": "", "full": ""}

        if latest_kobo_ctx:
            koreader_meta = {
                "createTime": int(latest_kobo_ctx["koreader_create_time"] or 0),
                "reviewTime": latest_kobo_ctx["koreader_review_time"],
                "dueTime": int(latest_kobo_ctx["koreader_due_time"] or 0),
                "reviewCount": int(latest_kobo_ctx["koreader_review_count"] or 0),
                "streakCount": int(latest_kobo_ctx["koreader_streak_count"] or 0),
            }
        else:
            koreader_meta = {
                "createTime": int(w["created_at"] // 1000),
                "reviewTime": None,
                "dueTime": 0,
                "reviewCount": 0,
                "streakCount": 0,
            }

        if koreader_meta["reviewCount"] > 0:
            koreader_reviewed += 1

        chars = extract_cjk_chars(wid)
        shared_content_chars = [
            ch for ch in dict.fromkeys(chars)
            if ch in morpheme_clusters_raw and ch not in FUNCTION_CHARS
        ]
        shared_all_chars = [
            ch for ch in dict.fromkeys(chars) if ch in morpheme_clusters_raw
        ]
        peer_words: set[str] = set()
        for ch in shared_content_chars:
            for peer in morpheme_clusters_raw[ch]:
                if peer != wid:
                    peer_words.add(peer)

        raw_contrasts = _safe_json_loads(w["contrast_words_json"], [])
        contrast_words = [
            cw for cw in raw_contrasts if cw in active_word_ids and cw != wid
        ]

        breakdown = _safe_json_loads(
            w["score_breakdown_json"],
            {"frequency": 0.0, "utility": 0.0, "morphemeLeverage": 0.0},
        )

        words_out.append(
            {
                "id": wid,
                "seq": int(w["seq"]),
                "word": w["word"],
                "pinyin": word_pinyin,
                "syllables": word_syllables,
                "pinyinOverride": w["pinyin_override"],
                "pos": w["pos"] or "",
                "dictionary": dict_info,
                "meaning": w["meaning"] or "",
                "contextMeaning": w["context_meaning"] or "",
                "usageNote": w["usage_note"] or "",
                "fullExpression": w["full_expression"],
                "hsk": int(w["hsk"] or 0),
                "usefulness": int(w["usefulness"] if w["usefulness"] is not None else 3),
                "register": w["register"] or "general",
                "zipf": float(w["zipf"] or 0.0),
                "charZipf": float(w["char_zipf"] or 0.0),
                "priorityScore": float(w["priority_score"] or 0.0),
                "priorityTier": int(w["priority_tier"] or 3),
                "priorityRank": int(w["priority_rank"] or 0),
                "studyOrder": int(w["study_order"] or 0),
                "scoreBreakdown": breakdown,
                "clusterId": w["cluster_id"] or "",
                "contrastWords": contrast_words,
                "contrastNote": w["contrast_note"] or "",
                "morphemes": shared_content_chars,
                "allSharedMorphemes": shared_all_chars,
                "morphemePeers": sorted(peer_words),
                "book": primary_book,
                "context": legacy_ctx,
                "koreader": koreader_meta,
                # Phase 2+ extensions (SPEC §5.1)
                "contexts": encounters_out,
                "encounterCount": len(encounters_out),
                "sourceTypes": source_types_seen,
                "enrichmentStatus": status,
                "enrichmentError": w["enrichment_error"],
                "primaryContextId": int(primary_ctx["id"]) if primary_ctx else None,
                "createdAt": int(w["created_at"]),
            }
        )

    word_lookup = {w["id"]: w for w in words_out}
    words_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for w in words_out:
        if w["clusterId"]:
            words_by_cluster[w["clusterId"]].append(w)

    semantic_clusters_out: list[dict[str, Any]] = []
    for c in cluster_rows:
        c_words = sorted(
            words_by_cluster.get(c["id"], []),
            key=lambda item: (-item["priorityScore"], -item["zipf"], item["word"]),
        )
        avg_prio = (
            round(sum(item["priorityScore"] for item in c_words) / len(c_words), 1)
            if c_words
            else 0.0
        )
        tier1_count = sum(1 for item in c_words if item["priorityTier"] == 1)

        raw_guides = _safe_json_loads(c["contrast_guides_json"], [])
        filtered_guides: list[dict[str, Any]] = []
        for g in raw_guides:
            if not isinstance(g, dict):
                continue
            g_words = [gw for gw in (g.get("words") or []) if gw in active_word_ids]
            if len(g_words) >= 2:
                filtered_guides.append({"words": g_words, "note": str(g.get("note") or "")})

        semantic_clusters_out.append(
            {
                "id": c["id"],
                "name": c["name"],
                "zhName": c["zh_name"],
                "summary": c["summary"] or "",
                "wordCount": len(c_words),
                "avgPriority": avg_prio,
                "tier1Count": tier1_count,
                "words": [item["id"] for item in c_words],
                "contrastGuides": filtered_guides,
            }
        )
    semantic_clusters_out.sort(key=lambda c: (-c["avgPriority"], -c["wordCount"], c["id"]))

    morpheme_clusters_out: list[dict[str, Any]] = []
    for ch, ws in morpheme_clusters_raw.items():
        sorted_ws = sorted(ws, key=lambda wid: (-word_lookup[wid]["priorityScore"], wid))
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
        key=lambda m: (m["isFunctionChar"], -m["wordCount"], -m["avgPriority"], m["char"])
    )

    books_out = [
        {"name": name, "count": cnt}
        for name, cnt in sorted(book_counts.items(), key=lambda x: (-x[1], x[0]))
    ]
    sources_out = [
        {"sourceType": st, "name": name, "count": cnt}
        for (st, name), cnt in sorted(source_counts.items(), key=lambda x: (-x[1], x[0][0], x[0][1]))
    ]
    tier_counts = {
        str(t): sum(1 for w in words_out if w["priorityTier"] == t)
        for t in (1, 2, 3, 4)
    }

    return {
        "datasetVersion": dataset_version,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "sourceDb": "moci.sqlite3",
        "stats": {
            "totalWords": len(words_out),
            "enrichedWords": enriched_count,
            "pendingWords": pending_count,
            "failedWords": failed_count,
            "cedictExactMatches": cedict_exact_count,
            "semanticClusterCount": len(semantic_clusters_out),
            "contentMorphemeCount": sum(
                1 for m in morpheme_clusters_out if not m["isFunctionChar"]
            ),
            "tierCounts": tier_counts,
            "koreaderReviewed": koreader_reviewed,
        },
        "tiers": TIERS_META,
        "books": books_out,
        "sources": sources_out,
        "semanticClusters": semantic_clusters_out,
        "morphemeClusters": morpheme_clusters_out,
        "words": words_out,
    }
