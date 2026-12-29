"""Pure-Python EPUB 3 Study Digest generator optimized for Kobo e-ink readers.

Zero heavy dependencies: uses Python's stdlib `zipfile`, clean XHTML 1.1 / EPUB 3
documents, EPUB 3 `nav.xhtml` + EPUB 2 `toc.ncx` fallback, and monochrome e-ink
CSS designed for crisp rendering in KOReader and Kobo Nickel.
"""

from __future__ import annotations

import io
import re
import uuid
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any
from xml.sax.saxutils import escape

import aiosqlite

from backend.db import now_ms
from backend.scoring import TIERS_META, build_dataset_payload

_XML_ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_TIER_LABEL_MAP: dict[int, tuple[str, str]] = {
    int(t["tier"]): (str(t["label"]), str(t["zhLabel"])) for t in TIERS_META
}

EPUB_CSS = """\
@charset "UTF-8";

body {
  margin: 0.9em 1.0em;
  padding: 0;
  background: #ffffff;
  color: #000000;
  font-family: "Songti SC", "Noto Serif CJK SC", "Source Han Serif SC", "PingFang SC", Georgia, serif;
  font-size: 1em;
  line-height: 1.55;
}

h1, h2, h3, h4 {
  color: #000000;
  font-weight: bold;
  line-height: 1.25;
  page-break-after: avoid;
  break-after: avoid;
}

.title-page {
  margin-top: 1.5em;
}

.brand-title {
  font-size: 1.85em;
  margin: 0 0 0.25em 0;
  border-bottom: 2px solid #000000;
  padding-bottom: 0.35em;
}

.subtitle {
  font-size: 1.05em;
  margin: 0.3em 0 1.2em 0;
}

.summary-box {
  border: 1px solid #000000;
  padding: 0.8em 1.0em;
  margin: 1.0em 0;
}

.summary-list {
  margin: 0.3em 0 0 1.2em;
  padding: 0;
}

.summary-list li {
  margin: 0.25em 0;
}

.toc-list {
  list-style-type: none;
  padding-left: 0;
  margin: 0.8em 0;
}

.toc-list li {
  margin: 0.45em 0;
  padding-bottom: 0.25em;
  border-bottom: 1px dotted #666666;
}

.toc-list a {
  color: #000000;
  text-decoration: none;
}

.chapter-header {
  border-bottom: 2px solid #000000;
  padding-bottom: 0.5em;
  margin-bottom: 1.1em;
}

.chapter-zh {
  font-size: 1.5em;
  margin: 0 0 0.15em 0;
}

.chapter-en {
  font-size: 1.05em;
  font-weight: normal;
  margin: 0 0 0.35em 0;
}

.chapter-summary {
  font-size: 0.92em;
  margin: 0.25em 0 0 0;
}

.contrast-section {
  border: 1px solid #000000;
  padding: 0.7em 0.9em;
  margin: 0.9em 0 1.3em 0;
}

.contrast-section-title {
  font-size: 1.02em;
  margin: 0 0 0.5em 0;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.contrast-item {
  margin: 0.45em 0;
  padding-top: 0.35em;
  border-top: 1px dotted #666666;
}

.contrast-item:first-of-type {
  border-top: none;
  padding-top: 0;
}

.contrast-pair {
  font-weight: bold;
  margin-bottom: 0.15em;
}

.word-entry {
  border-top: 1px solid #000000;
  padding: 0.95em 0 0.8em 0;
  margin: 0.6em 0;
  page-break-inside: avoid;
  break-inside: avoid;
}

.word-top {
  margin: 0 0 0.2em 0;
}

.headword {
  font-size: 1.6em;
  font-weight: bold;
  margin-right: 0.35em;
}

.full-expr {
  font-size: 0.95em;
  margin-right: 0.35em;
}

.pinyin-line {
  font-size: 1.08em;
  margin: 0.1em 0 0.35em 0;
}

.tone-num {
  font-size: 0.72em;
  vertical-align: super;
  margin-left: 0.04em;
}

.badge-row {
  margin: 0.25em 0 0.55em 0;
  font-size: 0.82em;
}

.badge {
  display: inline-block;
  border: 1px solid #000000;
  padding: 0.08em 0.42em;
  margin: 0.12em 0.3em 0.12em 0;
}

.context-box {
  border-left: 3px solid #000000;
  padding: 0.25em 0 0.25em 0.75em;
  margin: 0.55em 0;
}

.context-sentence {
  margin: 0 0 0.2em 0;
  font-size: 1.0em;
}

.target-word {
  font-weight: bold;
  text-decoration: underline;
}

.book-source {
  font-size: 0.84em;
  font-style: italic;
  margin: 0;
}

.section-label {
  font-weight: bold;
  font-size: 0.9em;
}

.detail-block {
  margin: 0.45em 0;
  font-size: 0.95em;
}

.dict-box {
  margin: 0.5em 0;
  padding-top: 0.35em;
  border-top: 1px dotted #666666;
  font-size: 0.92em;
}

.dict-entry {
  margin: 0.25em 0;
}

.dict-head {
  font-weight: bold;
}

.dict-cl {
  font-size: 0.88em;
  font-style: italic;
}

.contrast-note-box {
  margin: 0.5em 0 0 0;
  padding: 0.4em 0.65em;
  border: 1px dashed #000000;
  font-size: 0.9em;
}

.muted {
  font-style: italic;
  font-size: 0.9em;
}
"""


def _xml_text(text: Any) -> str:
    """Strip illegal XML 1.0 control characters and escape XML special entities."""
    if text is None:
        return ""
    cleaned = _XML_ILLEGAL_CTRL_RE.sub("", str(text))
    return escape(cleaned, {'"': "&quot;", "'": "&apos;"})


def _render_pinyin_xhtml(word: dict[str, Any]) -> str:
    """Format tone-marked pinyin with superscript tone numbers (e.g. `tòu<sup>4</sup> míng<sup>2</sup>`)."""
    syllables = word.get("syllables") or []
    parts: list[str] = []
    for syl in syllables:
        if not isinstance(syl, dict):
            continue
        txt = _xml_text(syl.get("text") or "")
        if not txt:
            continue
        tone = syl.get("tone")
        try:
            tone_int = int(tone)
        except (TypeError, ValueError):
            tone_int = 0
        if 1 <= tone_int <= 5:
            parts.append(f'{txt}<sup class="tone-num">{tone_int}</sup>')
        else:
            parts.append(txt)
    if parts:
        return " ".join(parts)
    return _xml_text(word.get("pinyin") or "")


def _render_context_sentence_xhtml(word: dict[str, Any]) -> tuple[str, str]:
    """Return `(sentence_inner_xhtml, book_title)` with the target word bolded."""
    headword = str(word.get("word") or "")
    ctx = word.get("context") or {}
    prev_txt = str(ctx.get("prev") or "")
    next_txt = str(ctx.get("next") or "")
    full_txt = str(ctx.get("full") or "")
    book = str(word.get("book") or "")

    # Prefer matchedText from primary encounter if available (e.g., Traditional form)
    matched_text = headword
    contexts = word.get("contexts") or []
    if contexts and isinstance(contexts[0], dict):
        matched_text = str(contexts[0].get("matchedText") or headword) or headword
        if not book:
            book = str(contexts[0].get("sourceTitle") or "")

    if prev_txt or next_txt:
        sentence_html = (
            f"{_xml_text(prev_txt)}"
            f'<strong class="target-word">{_xml_text(headword)}</strong>'
            f"{_xml_text(next_txt)}"
        )
        return sentence_html, book

    if full_txt:
        target = headword if headword and headword in full_txt else (
            matched_text if matched_text and matched_text in full_txt else ""
        )
        if target:
            idx = full_txt.index(target)
            before = full_txt[:idx]
            after = full_txt[idx + len(target) :]
            sentence_html = (
                f"{_xml_text(before)}"
                f'<strong class="target-word">{_xml_text(target)}</strong>'
                f"{_xml_text(after)}"
            )
            return sentence_html, book
        return _xml_text(full_txt), book

    return "", book


def _render_word_entry_xhtml(word: dict[str, Any], srs_row: dict[str, Any] | None, now: int) -> str:
    headword = str(word.get("word") or "")
    full_expr = word.get("fullExpression")
    pinyin_html = _render_pinyin_xhtml(word)
    pos = str(word.get("pos") or "").strip()
    tier = int(word.get("priorityTier") or 3)
    tier_en, tier_zh = _TIER_LABEL_MAP.get(tier, (f"Tier {tier}", ""))
    hsk = int(word.get("hsk") or 0)
    register = str(word.get("register") or "").strip()

    if srs_row is None:
        srs_badge = "New"
    elif int(srs_row["due_at"]) <= now:
        srs_badge = "Due"
    else:
        srs_badge = str(srs_row.get("status") or "Review").capitalize()

    badges: list[str] = [f"Tier {tier} · {tier_zh}" if tier_zh else f"Tier {tier} · {tier_en}"]
    if pos:
        badges.append(pos)
    if hsk > 0:
        badges.append(f"HSK {hsk}")
    if register and register != "general":
        badges.append(register)
    badges.append(srs_badge)

    badge_html = "".join(f'<span class="badge">{_xml_text(b)}</span>' for b in badges)

    blocks: list[str] = []
    blocks.append('<div class="word-entry">')

    full_expr_html = (
        f' <span class="full-expr">({_xml_text(full_expr)})</span>'
        if full_expr and str(full_expr) != headword
        else ""
    )
    blocks.append(
        f'<div class="word-top"><span class="headword">{_xml_text(headword)}</span>'
        f"{full_expr_html}</div>"
    )
    if pinyin_html:
        blocks.append(f'<div class="pinyin-line">{pinyin_html}</div>')
    blocks.append(f'<div class="badge-row">{badge_html}</div>')

    # Context sentence
    sentence_html, book_title = _render_context_sentence_xhtml(word)
    if sentence_html:
        book_html = (
            f'<p class="book-source">— 《{_xml_text(book_title)}》</p>'
            if book_title and book_title != "Unknown"
            else ""
        )
        blocks.append(
            f'<div class="context-box">'
            f'<p class="context-sentence">{sentence_html}</p>'
            f"{book_html}"
            f"</div>"
        )

    # LLM Contextual Explanation + Meaning + Usage & Collocation
    context_meaning = str(word.get("contextMeaning") or "").strip()
    meaning = str(word.get("meaning") or "").strip()
    usage_note = str(word.get("usageNote") or "").strip()

    if context_meaning:
        blocks.append(
            f'<p class="detail-block"><span class="section-label">Contextual Explanation: </span>'
            f"{_xml_text(context_meaning)}</p>"
        )
    if meaning and meaning != context_meaning:
        blocks.append(
            f'<p class="detail-block"><span class="section-label">Meaning: </span>'
            f"{_xml_text(meaning)}</p>"
        )
    if usage_note:
        blocks.append(
            f'<p class="detail-block"><span class="section-label">Usage &amp; Collocation: </span>'
            f"{_xml_text(usage_note)}</p>"
        )
    if not context_meaning and not meaning and word.get("enrichmentStatus") != "ready":
        blocks.append(
            '<p class="detail-block muted">AI contextual explanation pending enrichment.</p>'
        )

    # CC-CEDICT dictionary glosses
    dict_info = word.get("dictionary") or {}
    dict_entries = dict_info.get("entries") or []
    if dict_entries:
        dict_parts: list[str] = [
            '<div class="dict-box"><span class="section-label">CC-CEDICT Dictionary:</span>'
        ]
        for entry in dict_entries:
            if not isinstance(entry, dict):
                continue
            ehw = str(entry.get("headword") or "")
            etrad = entry.get("traditional")
            epy = str(entry.get("pinyin") or "")
            defs = [str(d) for d in (entry.get("definitions") or []) if d]
            cls = [str(c) for c in (entry.get("classifiers") or []) if c]

            head_bits = [_xml_text(ehw)]
            if etrad and etrad != ehw:
                head_bits.append(f" (繁: {_xml_text(etrad)})")
            if epy:
                head_bits.append(f" [{_xml_text(epy)}]")

            defs_text = "; ".join(_xml_text(d) for d in defs)
            cl_html = (
                f' <span class="dict-cl">Measure words (CL): {", ".join(_xml_text(c) for c in cls)}</span>'
                if cls
                else ""
            )
            dict_parts.append(
                f'<div class="dict-entry"><span class="dict-head">{"".join(head_bits)}</span>: '
                f"{defs_text}{cl_html}</div>"
            )
        dict_parts.append("</div>")
        blocks.append("".join(dict_parts))

    # Near-Synonym Contrast note
    contrast_note = str(word.get("contrastNote") or "").strip()
    contrast_words = [str(cw) for cw in (word.get("contrastWords") or []) if cw]
    if contrast_note or contrast_words:
        cw_prefix = (
            f" [{', '.join(_xml_text(cw) for cw in contrast_words)}]"
            if contrast_words
            else ""
        )
        note_body = f": {_xml_text(contrast_note)}" if contrast_note else ""
        blocks.append(
            f'<div class="contrast-note-box">'
            f'<span class="section-label">Near-Synonym Contrast{cw_prefix}</span>{note_body}'
            f"</div>"
        )

    blocks.append("</div>")
    return "\n".join(blocks)


def _wrap_xhtml(title: str, body_html: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh" lang="zh">\n'
        "<head>\n"
        '  <meta charset="UTF-8" />\n'
        f"  <title>{_xml_text(title)}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="styles.css" />\n'
        "</head>\n"
        "<body>\n"
        f"{body_html}\n"
        "</body>\n"
        "</html>\n"
    )


def _build_container_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml" />\n'
        "  </rootfiles>\n"
        "</container>\n"
    )


def _build_nav_xhtml(book_title: str, chapters: list[dict[str, Any]]) -> str:
    items = ['      <li><a href="title.xhtml">Cover &amp; Digest Summary</a></li>']
    for ch in chapters:
        label = (
            f'{ch["zhName"]} — {ch["name"]} ({len(ch["words"])})'
            if ch["zhName"]
            else f'{ch["name"]} ({len(ch["words"])})'
        )
        items.append(
            f'      <li><a href="{_xml_text(ch["href"])}">{_xml_text(label)}</a></li>'
        )
    body = (
        '  <nav epub:type="toc" id="toc">\n'
        "    <h1>Table of Contents / 目录</h1>\n"
        '    <ol class="toc-list">\n'
        + "\n".join(items)
        + "\n    </ol>\n"
        "  </nav>"
    )
    return _wrap_xhtml(f"{book_title} — Contents", body)


def _build_toc_ncx(book_uid: str, book_title: str, chapters: list[dict[str, Any]]) -> str:
    nav_points: list[str] = [
        '    <navPoint id="navpoint-1" playOrder="1">\n'
        "      <navLabel><text>Cover &amp; Digest Summary</text></navLabel>\n"
        '      <content src="title.xhtml" />\n'
        "    </navPoint>"
    ]
    for idx, ch in enumerate(chapters, start=2):
        label = (
            f'{ch["zhName"]} — {ch["name"]} ({len(ch["words"])})'
            if ch["zhName"]
            else f'{ch["name"]} ({len(ch["words"])})'
        )
        nav_points.append(
            f'    <navPoint id="navpoint-{idx}" playOrder="{idx}">\n'
            f"      <navLabel><text>{_xml_text(label)}</text></navLabel>\n"
            f'      <content src="{_xml_text(ch["href"])}" />\n'
            "    </navPoint>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="{_xml_text(book_uid)}" />\n'
        '    <meta name="dtb:depth" content="1" />\n'
        '    <meta name="dtb:totalPageCount" content="0" />\n'
        '    <meta name="dtb:maxPageNumber" content="0" />\n'
        "  </head>\n"
        f"  <docTitle><text>{_xml_text(book_title)}</text></docTitle>\n"
        "  <navMap>\n"
        + "\n".join(nav_points)
        + "\n  </navMap>\n"
        "</ncx>\n"
    )


def _build_content_opf(
    book_uid: str,
    book_title: str,
    modified_iso: str,
    chapters: list[dict[str, Any]],
) -> str:
    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav" />',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml" />',
        '    <item id="css" href="styles.css" media-type="text/css" />',
        '    <item id="title" href="title.xhtml" media-type="application/xhtml+xml" />',
    ]
    spine_lines = [
        '    <itemref idref="title" />',
        '    <itemref idref="nav" />',
    ]
    for ch in chapters:
        manifest_lines.append(
            f'    <item id="{_xml_text(ch["id"])}" href="{_xml_text(ch["href"])}" '
            'media-type="application/xhtml+xml" />'
        )
        spine_lines.append(f'    <itemref idref="{_xml_text(ch["id"])}" />')

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="bookid">{_xml_text(book_uid)}</dc:identifier>\n'
        f"    <dc:title>{_xml_text(book_title)}</dc:title>\n"
        "    <dc:language>zh</dc:language>\n"
        "    <dc:language>en</dc:language>\n"
        "    <dc:creator>墨词 MoCi</dc:creator>\n"
        f'    <meta property="dcterms:modified">{_xml_text(modified_iso)}</meta>\n'
        "  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_lines)
        + "\n  </manifest>\n"
        '  <spine toc="ncx">\n'
        + "\n".join(spine_lines)
        + "\n  </spine>\n"
        "</package>\n"
    )


def _select_digest_words(
    all_words: list[dict[str, Any]],
    srs_map: dict[str, dict[str, Any]],
    *,
    scope: str,
    tier: int | None,
    cluster_id: str | None,
    limit: int,
    now: int,
) -> tuple[list[dict[str, Any]], int]:
    """Filter and prioritize words according to scope, tier, cluster_id, and limit."""
    filtered = all_words
    if tier is not None:
        filtered = [w for w in filtered if int(w.get("priorityTier") or 0) == tier]
    if cluster_id:
        filtered = [w for w in filtered if str(w.get("clusterId") or "") == cluster_id]

    due_words: list[dict[str, Any]] = []
    unseen_words: list[dict[str, Any]] = []
    upcoming_words: list[dict[str, Any]] = []

    for w in filtered:
        st = srs_map.get(w["id"])
        if st is None:
            unseen_words.append(w)
        elif int(st["due_at"]) <= now:
            due_words.append(w)
        else:
            upcoming_words.append(w)

    def _study_key(w: dict[str, Any]) -> tuple[int, int, float, str]:
        return (
            int(w.get("studyOrder") or 999999),
            int(w.get("priorityRank") or 999999),
            -float(w.get("priorityScore") or 0.0),
            str(w.get("word") or ""),
        )

    due_words.sort(key=lambda w: (int(srs_map[w["id"]]["due_at"]), *_study_key(w)))
    unseen_words.sort(key=_study_key)
    upcoming_words.sort(key=lambda w: (int(srs_map[w["id"]]["due_at"]), *_study_key(w)))

    norm_scope = (scope or "due_and_next").strip().lower()
    if norm_scope == "due":
        ordered = due_words
    elif norm_scope == "all":
        ordered = sorted(filtered, key=_study_key)
    else:
        # "due_and_next" / "recommended" / default
        ordered = due_words + unseen_words + upcoming_words

    selected = ordered[:limit]
    due_in_selected = sum(
        1 for w in selected if w["id"] in srs_map and int(srs_map[w["id"]]["due_at"]) <= now
    )
    return selected, due_in_selected


async def generate_study_digest_epub(
    conn: aiosqlite.Connection,
    *,
    scope: str = "due_and_next",
    tier: int | None = None,
    cluster_id: str | None = None,
    limit: int = 25,
) -> tuple[bytes, str]:
    """Build a Kobo-friendly EPUB 3 Study Digest and return `(epub_bytes, filename)`."""
    clamped_limit = max(1, min(100, int(limit)))
    now_dt = datetime.now(timezone.utc)
    date_str = now_dt.date().isoformat()
    modified_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    now = now_ms()

    dataset = await build_dataset_payload(conn)
    srs_cur = await conn.execute(
        "SELECT word_id, status, reps, lapses, interval_days, due_at FROM srs_state"
    )
    srs_map = {str(r["word_id"]): dict(r) for r in await srs_cur.fetchall()}

    selected_words, due_selected = _select_digest_words(
        dataset["words"],
        srs_map,
        scope=scope,
        tier=tier,
        cluster_id=cluster_id,
        limit=clamped_limit,
        now=now,
    )

    cluster_meta_by_id: dict[str, dict[str, Any]] = {
        str(c["id"]): c for c in dataset["semanticClusters"]
    }
    cluster_order_index: dict[str, int] = {
        str(c["id"]): idx for idx, c in enumerate(dataset["semanticClusters"])
    }

    words_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for w in selected_words:
        cid = str(w.get("clusterId") or "")
        if cid not in cluster_meta_by_id:
            cid = "__unclustered__"
        words_by_cluster[cid].append(w)

    ordered_cids = sorted(
        words_by_cluster.keys(),
        key=lambda cid: (
            1 if cid == "__unclustered__" else 0,
            cluster_order_index.get(cid, 999999),
            cid,
        ),
    )

    book_title = f"墨词 MoCi Study Digest — {date_str}"
    book_uid = f"urn:uuid:{uuid.uuid4()}"
    filename = f"moci-digest-{date_str}.epub"

    chapters: list[dict[str, Any]] = []
    if not ordered_cids:
        empty_body = (
            '<div class="chapter-header">'
            '<h1 class="chapter-zh">今日暂无待复习词汇</h1>'
            '<p class="chapter-en">No matching words for this digest filter</p>'
            "</div>"
            '<p class="detail-block">Try broadening your scope, tier, or cluster filter in MoCi.</p>'
        )
        chapters.append(
            {
                "id": "ch01",
                "href": "chapter-01.xhtml",
                "zhName": "今日暂无词汇",
                "name": "No Matching Words",
                "words": [],
                "xhtml": _wrap_xhtml("No Matching Words", empty_body),
            }
        )
    else:
        for ch_idx, cid in enumerate(ordered_cids, start=1):
            c_words = words_by_cluster[cid]
            meta = cluster_meta_by_id.get(cid)
            if meta is not None:
                c_name = str(meta["name"])
                c_zh = str(meta["zhName"])
                c_summary = str(meta.get("summary") or "")
                c_guides = list(meta.get("contrastGuides") or [])
            else:
                c_name = "Unclustered & Pending Enrichment"
                c_zh = "待归类词汇"
                c_summary = "Recently captured words awaiting semantic clustering."
                c_guides = []

            parts: list[str] = [
                '<div class="chapter-header">',
                f'  <h1 class="chapter-zh">{_xml_text(c_zh)}</h1>',
                f'  <p class="chapter-en">{_xml_text(c_name)} ({len(c_words)} '
                f'{"word" if len(c_words) == 1 else "words"})</p>',
            ]
            if c_summary:
                parts.append(f'  <p class="chapter-summary">{_xml_text(c_summary)}</p>')
            parts.append("</div>")

            if c_guides:
                parts.append('<div class="contrast-section">')
                parts.append(
                    '  <h2 class="contrast-section-title">Contrast Guides · 近义词辨析</h2>'
                )
                for g in c_guides:
                    g_words = [str(gw) for gw in (g.get("words") or []) if gw]
                    g_note = str(g.get("note") or "").strip()
                    if not g_words or not g_note:
                        continue
                    pair_label = " vs ".join(_xml_text(gw) for gw in g_words)
                    parts.append('  <div class="contrast-item">')
                    parts.append(f'    <div class="contrast-pair">{pair_label}</div>')
                    parts.append(f"    <div>{_xml_text(g_note)}</div>")
                    parts.append("  </div>")
                parts.append("</div>")

            for w in c_words:
                parts.append(_render_word_entry_xhtml(w, srs_map.get(w["id"]), now))

            ch_id = f"ch{ch_idx:02d}"
            ch_href = f"chapter-{ch_idx:02d}.xhtml"
            ch_title = f"{c_zh} — {c_name}"
            chapters.append(
                {
                    "id": ch_id,
                    "href": ch_href,
                    "zhName": c_zh,
                    "name": c_name,
                    "words": c_words,
                    "xhtml": _wrap_xhtml(ch_title, "\n".join(parts)),
                }
            )

    # Title page
    filter_bits = [f"Scope: {scope}"]
    if tier is not None:
        filter_bits.append(f"Tier {tier}")
    if cluster_id:
        filter_bits.append(f"Cluster: {cluster_id}")

    tier_breakdown = defaultdict(int)
    for w in selected_words:
        tier_breakdown[int(w.get("priorityTier") or 3)] += 1
    tier_summary = ", ".join(
        f"Tier {t}: {tier_breakdown[t]}" for t in (1, 2, 3, 4) if tier_breakdown[t] > 0
    )

    title_body_parts = [
        '<div class="title-page">',
        f'  <h1 class="brand-title">{_xml_text(book_title)}</h1>',
        '  <p class="subtitle">Offline Chinese Vocabulary &amp; Contrast Study Digest for Kobo E-Ink</p>',
        '  <div class="summary-box">',
        '    <ul class="summary-list">',
        f'      <li><strong>Words Included:</strong> {len(selected_words)} '
        f'(Due now: {due_selected} · New/Next: {len(selected_words) - due_selected})</li>',
        f'      <li><strong>Semantic Clusters:</strong> {len(ordered_cids)}</li>',
        f'      <li><strong>Selection:</strong> {_xml_text(" · ".join(filter_bits))}</li>',
    ]
    if tier_summary:
        title_body_parts.append(
            f'      <li><strong>Priority Tiers:</strong> {_xml_text(tier_summary)}</li>'
        )
    title_body_parts.extend(
        [
            "    </ul>",
            "  </div>",
            '  <p class="detail-block">Words are grouped by semantic cluster with cluster-level '
            "Contrast Guides at the start of each chapter, followed by your Kobo reading context, "
            "contextual explanation, CC-CEDICT dictionary glosses, and near-synonym notes.</p>",
            "</div>",
        ]
    )
    title_xhtml = _wrap_xhtml(book_title, "\n".join(title_body_parts))

    nav_xhtml = _build_nav_xhtml(book_title, chapters)
    toc_ncx = _build_toc_ncx(book_uid, book_title, chapters)
    content_opf = _build_content_opf(book_uid, book_title, modified_iso, chapters)
    container_xml = _build_container_xml()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w") as zf:
        # EPUB 3 spec: mimetype MUST be first entry, stored uncompressed, no extra fields
        mime_info = zipfile.ZipInfo("mimetype")
        mime_info.compress_type = zipfile.ZIP_STORED
        zf.writestr(mime_info, b"application/epub+zip")

        zf.writestr(
            "META-INF/container.xml",
            container_xml.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/content.opf",
            content_opf.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/styles.css",
            EPUB_CSS.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/title.xhtml",
            title_xhtml.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            nav_xhtml.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(
            "OEBPS/toc.ncx",
            toc_ncx.encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        for ch in chapters:
            zf.writestr(
                f'OEBPS/{ch["href"]}',
                ch["xhtml"].encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )

    return buf.getvalue(), filename
