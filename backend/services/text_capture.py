"""Mobile & Desktop text capture service (SPEC §4.2, §5.4, §7.2).

Provides:
- `strip_quote_boilerplate`: removes WeChat Read / Kindle / Zhihu / Xiaohongshu
  share wrappers and extracts trailing `《书名》` citations.
- `validate_source_url`: strict `http://` or `https://` validation (zero SSRF).
- `extract_text_candidates`: OpenCC `tw2s` normalization, CC-CEDICT greedy
  longest-match segmentation, trivial HSK-1–2/function stop-word filtering,
  and learner-value ranking (unseen first, lower Zipf / multi-char compounds first).
- `capture_text_word`: end-to-end atomic text/manual capture with Traditional→Simplified
  merging, `dedup_hash` idempotency, archive resurrection, SRS preservation,
  per-context polyphone enrichment enqueueing, and bounded `waitForEnrichment`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiosqlite
import httpx
import wordfreq

from backend.auth import ApiError
from backend.config import get_settings
from backend.db import (
    get_read_conn,
    increment_dataset_version,
    next_word_seq,
    now_ms,
    write_transaction,
)
from backend.scoring import (
    FUNCTION_CHARS,
    _STRIP_PUNCT_CHARS,
    clean_context,
    compute_dedup_hash,
    compute_provisional_word_fields,
    extract_cjk_chars,
    get_pinyin_data,
    load_cedict,
    normalize_text,
    normalize_word,
    normalize_ws,
    recompute_all_rankings,
)
from backend.services.enrichment import (
    enqueue_enrichment,
    is_enrichment_worker_active,
    run_enrichment_once,
)

logger = logging.getLogger("moci.text_capture")

WAIT_FOR_ENRICHMENT_TIMEOUT_SECONDS = 8.0
WAIT_FOR_ENRICHMENT_POLL_SECONDS = 0.12
MAX_CANDIDATES_DEFAULT = 10
MAX_FULL_CONTEXT_FALLBACK_CHARS = 300

_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

# Leading WeChat Read metadata headers (e.g. "◆ 2024/01/01 发表想法\n")
_LEADING_WECHAT_HEADER_RE = re.compile(
    r"^\s*[◆●•▪]\s*(?:\d{4}[/-]\d{1,2}[/-]\d{1,2}\s*)?(?:[发發]表想法|[划劃][线線]|[笔筆][记記])?\s*\n+",
)

# Trailing citation with 《书名》 (captures book title in group 1)
_TRAILING_BOOK_CITATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:[\s\n]*[—–\-－]{1,4}\s*|\s+)(?:摘自|[节節][选選]自|[选選]自|出自|[来來]自)\s*《([^》\n]{1,80})》"
        r"(?:\s*[（(][^）)\n]{1,40}[）)])?\s*$"
    ),
    re.compile(
        r"(?:[\s\n]*)(?:摘自|[节節][选選]自|[选選]自|出自)\s*《([^》\n]{1,80})》"
        r"(?:\s*[（(][^）)\n]{1,40}[）)])?\s*$"
    ),
    re.compile(
        r"(?:[\s\n]*[—–\-－]{1,4}\s*)《([^》\n]{1,80})》"
        r"(?:\s*[（(][^）)\n]{1,40}[）)])?\s*$"
    ),
)

# Trailing app share footers (WeChat Read, Kindle, Zhihu, Xiaohongshu, Douban, etc.)
_TRAILING_APP_SHARE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:[\s\n]*[—–\-－]{0,4}\s*)(?:[来來]自|分享自|[转轉]自|通[过過])\s*"
        r"(?:微信[读讀][书書]|微信公[众眾][号號]|微信|知乎|小[红紅][书書]|豆瓣|得到|Kindle|Apple\s*Books|"
        r"[苹蘋]果[图圖][书書]|多看[阅閱][读讀]|掌[阅閱]|番茄小[说說]|起[点點][读讀][书書]|微博|"
        r"[哔嗶]哩[哔嗶]哩|B站|今日[头頭][条條]|[网網]易云[阅閱][读讀])"
        r"(?:\s*App|\s*客[户戶]端|\s*分享)?\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:[\s\n]*)(?:[从從]您的\s*Kindle\s*分享|Shared\s+from\s+Kindle|Sent\s+from\s+Kindle)\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:[\s\n]*[—–\-－]{0,4}\s*)分享自\s*[^\n《》]{1,24}\s*$",
    ),
)

_OUTER_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("「", "」"),
    ("『", "』"),
    ("“", "”"),
    ('"', '"'),
)

# Curated HSK-1–2 / high-frequency function & everyday stop words excluded from candidate picker
TRIVIAL_STOP_WORDS: frozenset[str] = frozenset({
    # Pronouns & demonstratives
    "我们", "你们", "他们", "她们", "它们", "自己", "大家", "别人", "人家",
    "什么", "怎么", "怎样", "怎么样", "为什么", "哪里", "哪儿", "哪个", "哪些",
    "这里", "这儿", "这个", "这些", "这样", "这么", "那里", "那儿", "那个", "那些", "那样", "那么",
    "谁的", "彼此", "各自", "某人", "某些",
    # Conjunctions, prepositions & discourse connectors
    "因为", "所以", "但是", "可是", "不过", "然而", "虽然", "尽管", "如果", "要是", "假如",
    "而且", "并且", "或者", "还是", "不仅", "不但", "不只", "只有", "只要", "除非", "无论", "不管",
    "然后", "接着", "后来", "最后", "同时", "此外", "另外", "其实", "当然", "本来", "原来",
    "关于", "对于", "通过", "根据", "按照", "除了", "以及", "由于", "为了", "因此", "于是", "所以",
    # Auxiliaries, modals & basic verbs
    "可以", "可能", "能够", "应该", "应当", "必须", "需要", "想要", "愿意", "愿意",
    "没有", "不是", "就是", "只是", "也是", "都是", "还是", "正是", "却是", "则是", "便是",
    "不会", "不能", "不要", "不想", "不用", "不能", "不可", "不得", "不该", "不用", "不知道",
    "已经", "正在", "曾经", "一直", "总是", "常常", "经常", "有时", "偶尔", "立刻", "马上",
    "开始", "结束", "继续", "完成", "知道", "觉得", "认为", "以为", "相信", "希望", "喜欢",
    "看到", "看见", "听到", "听见", "找到", "得到", "拿到", "做到", "想到", "来到", "回到",
    "出现", "发生", "变成", "成为", "进行", "开展", "举行", "使用", "利用", "采用",
    "让人", "令人", "使人", "使得", "告诉", "帮助", "准备", "打算", "决定", "同意", "明白",
    "说话", "吃饭", "喝水", "睡觉", "工作", "学习", "生活", "上班", "下班", "回家", "出去", "进来",
    # Adverbs & degree words
    "非常", "十分", "特别", "极其", "比较", "稍微", "有点", "有点儿", "一点", "一点儿",
    "很多", "不少", "许多", "一些", "所有", "一切", "全部", "完全", "几乎", "大概", "也许",
    "一定", "肯定", "确实", "真的", "实在", "居然", "竟然", "果然", "究竟", "到底", "终于",
    "非常", "更加", "越来越", "一样", "一起", "一般", "一下", "一下子", "一直", "一边",
    "是否", "如何", "为何", "何必", "何况",
    # Basic numbers, quantifiers, time & everyday HSK-1–2 nouns
    "一个", "两个", "三个", "几个", "每个", "各个", "整个", "第一", "第二", "第三",
    "今天", "明天", "昨天", "现在", "以前", "以后", "之前", "之后", "目前", "当时",
    "时候", "时间", "今天", "今年", "去年", "明年", "每天", "天天", "刚才", "刚刚",
    "地方", "东西", "事情", "问题", "办法", "方法", "意思", "原因", "结果", "情况",
    "人们", "人类", "男人", "女人", "孩子", "朋友", "老师", "学生", "同学", "家人",
    "妈妈", "爸爸", "哥哥", "姐姐", "弟弟", "妹妹", "先生", "小姐", "女士",
    "中国", "北京", "上海", "美国", "世界", "国家", "社会", "城市", "学校", "公司", "家里",
    "眼睛", "身体", "心里", "手里", "脸上", "头上", "身上", "脚下",
})

# Any 2-char word with Zipf >= this threshold is ultra-common HSK-1/2 vocabulary
ULTRA_COMMON_ZIPF_THRESHOLD = 5.45


def _strip_balanced_outer_quotes(text: str) -> str:
    """Strip one pair of matching outer quote marks only if they cleanly wrap the entire string."""
    s = text.strip()
    changed = True
    while changed and len(s) >= 2:
        changed = False
        for open_q, close_q in _OUTER_QUOTE_PAIRS:
            if s.startswith(open_q) and s.endswith(close_q):
                inner = s[len(open_q) : -len(close_q)]
                # Only unwrap if the closing quote does not appear earlier inside
                if close_q not in inner:
                    s = inner.strip()
                    changed = True
                    break
    return s


def strip_quote_boilerplate(context: str) -> tuple[str, str | None]:
    """Strip common Chinese reading/social app share wrappers and extract `《书名》` if present.

    Handles WeChat Read (`来自微信读书`, `——摘自《书名》`), Kindle (`从您的 Kindle 分享`),
    Zhihu/Xiaohongshu/Douban (`分享自...`), and outer quote wrappers (`「...」`, `“...”`).
    Returns `(cleaned_context, extracted_book_title_or_none)`.
    """
    if not context:
        return ("", None)

    text = context.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ("", None)

    text = _LEADING_WECHAT_HEADER_RE.sub("", text).strip()
    extracted_title: str | None = None

    # Iteratively peel trailing app share footers & 《书名》 citations in any order
    for _ in range(6):
        prev = text

        for pat in _TRAILING_APP_SHARE_PATTERNS:
            m = pat.search(text)
            if m:
                text = text[: m.start()].rstrip(" \t\n—–-－")
                break

        for pat in _TRAILING_BOOK_CITATION_PATTERNS:
            m = pat.search(text)
            if m:
                candidate_title = m.group(1).strip()
                if candidate_title and extracted_title is None:
                    extracted_title = candidate_title
                text = text[: m.start()].rstrip(" \t\n—–-－")
                break

        if text == prev:
            break

    cleaned = normalize_ws(text)
    cleaned = _strip_balanced_outer_quotes(cleaned)
    return (cleaned, extracted_title)


_X_STATUS_URL_RE = re.compile(
    r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/"
    r"(?:[A-Za-z0-9_]{1,32}|i/web)/status/(\d{1,25})(?:[/?#]\S*)?$",
    re.IGNORECASE,
)
_X_FETCH_TIMEOUT_SECONDS = 8.0


def extract_x_tweet_id(raw: str | None) -> str | None:
    """Return the numeric tweet ID if `raw` is strictly a single X/Twitter status URL."""
    if not raw:
        return None
    s = raw.strip()
    m = _X_STATUS_URL_RE.match(s)
    return m.group(1) if m else None


async def fetch_x_tweet_text(tweet_id: str) -> tuple[str, str, str]:
    """Fetch public tweet text via api.fxtwitter.com using a strictly validated numeric tweet ID.

    Returns `(tweet_text, source_title, canonical_url)`.
    Raises `ApiError(422, ...)` if the tweet cannot be retrieved or has no Chinese text.
    """
    if not re.fullmatch(r"\d{1,25}", tweet_id):
        raise ApiError(422, "VALIDATION_ERROR", "Invalid X/Twitter status ID.", {"field": "context"})

    endpoint = f"https://api.fxtwitter.com/status/{tweet_id}"
    try:
        async with httpx.AsyncClient(
            timeout=_X_FETCH_TIMEOUT_SECONDS,
            follow_redirects=False,
            headers={"User-Agent": "MoCi/1.0 (+https://github.com/conhuang/chinese-vocab)"},
        ) as client:
            resp = await client.get(endpoint)
    except httpx.HTTPError as exc:
        logger.warning("Failed fetching X status %s: %s", tweet_id, exc)
        raise ApiError(
            422,
            "X_FETCH_FAILED",
            "Could not fetch X post right now. Tip: use Copy Text on X and run Save to MoCi from clipboard.",
            {"field": "context"},
        ) from exc

    if resp.status_code != 200:
        raise ApiError(
            422,
            "X_FETCH_FAILED",
            "Could not fetch X post (it may be private or deleted). Tip: use Copy Text on X and run Save to MoCi from clipboard.",
            {"field": "context"},
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise ApiError(
            422,
            "X_FETCH_FAILED",
            "Unexpected response while fetching X post. Tip: use Copy Text on X instead.",
            {"field": "context"},
        ) from exc

    tweet = payload.get("tweet") if isinstance(payload, dict) else None
    if not isinstance(tweet, dict):
        raise ApiError(
            422,
            "X_FETCH_FAILED",
            "X post not found or unavailable. Tip: use Copy Text on X instead.",
            {"field": "context"},
        )

    text_parts: list[str] = []
    main_text = str(tweet.get("text") or "").strip()
    if main_text:
        text_parts.append(main_text)

    quote = tweet.get("quote")
    if isinstance(quote, dict):
        quote_text = str(quote.get("text") or "").strip()
        if quote_text and len(extract_cjk_chars(main_text)) < 4 and extract_cjk_chars(quote_text):
            text_parts.append(quote_text)

    # Strip t.co trailing links so they don't pollute context/candidates
    combined = re.sub(r"https?://t\.co/\S+", "", "\n".join(text_parts)).strip()
    author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
    screen_name = str(author.get("screen_name") or "").strip()
    source_title = f"X (@{screen_name})" if screen_name else "X Post"
    canonical_url = (
        f"https://x.com/{screen_name}/status/{tweet_id}"
        if screen_name
        else f"https://x.com/i/web/status/{tweet_id}"
    )

    if not extract_cjk_chars(combined):
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "That X post does not contain any Chinese text to extract.",
            {"field": "context"},
        )

    return (combined, source_title, canonical_url)


def validate_source_url(url: str | None) -> str | None:
    """Strictly validate that `sourceUrl` uses `http://` or `https://` with a non-empty host.

    Rejects `javascript:`, `data:`, `file:`, etc. with `ApiError(422, "VALIDATION_ERROR", ...)`.
    NEVER performs any outbound network request.
    """
    if url is None:
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "sourceUrl must be a valid http:// or https:// URL.",
            {"field": "sourceUrl"},
        )
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "sourceUrl must be a valid http:// or https:// URL.",
            {"field": "sourceUrl"},
        )
    return cleaned


def split_context_around_word(norm_context: str, word_id: str) -> dict[str, str]:
    """Split a Simplified-normalized context sentence around `word_id` via `clean_context()`."""
    ctx = normalize_ws(norm_context)
    if not ctx or ctx == word_id:
        return {"prev": "", "next": "", "full": ""}
    idx = ctx.find(word_id)
    if idx >= 0:
        prev_part = ctx[:idx]
        next_part = ctx[idx + len(word_id) :]
        return clean_context(prev_part, word_id, next_part)
    # Word does not appear verbatim in context: preserve cleaned sentence without fabricating spans
    return {"prev": "", "next": "", "full": ctx[:MAX_FULL_CONTEXT_FALLBACK_CHARS]}


def _segment_cedict_longest_match(
    text: str, cedict: dict[str, list[dict[str, Any]]]
) -> list[str]:
    """Segment Chinese text into CC-CEDICT tokens via greedy longest-match."""
    tokens: list[str] = []
    for run in _CJK_RUN_RE.findall(text):
        i = 0
        n = len(run)
        while i < n:
            matched = False
            max_len = min(8, n - i)
            for length in range(max_len, 0, -1):
                sub = run[i : i + length]
                entries = cedict.get(sub)
                if entries:
                    # Skip surname-only entries when longer/other segmentation might apply
                    if length >= 2 or not all(e.get("isSurname") for e in entries):
                        tokens.append(sub)
                        i += length
                        matched = True
                        break
            if not matched:
                i += 1
    return tokens


def _choose_primary_cedict_entry(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not entries:
        return None
    non_surname = [e for e in entries if not e.get("isSurname")]
    pool = non_surname if non_surname else entries
    return max(pool, key=lambda e: len(e.get("definitions") or []))


async def extract_text_candidates(
    conn: aiosqlite.Connection,
    raw_context: str,
    max_candidates: int = MAX_CANDIDATES_DEFAULT,
    fallback_title: str | None = None,
) -> dict[str, Any]:
    """Extract and rank learner-value vocabulary candidates from a Chinese sentence (SPEC §5.4)."""
    stripped_ctx, extracted_title = strip_quote_boilerplate(raw_context)
    cleaned_context = normalize_text(stripped_ctx)
    if extracted_title:
        extracted_title = extracted_title.strip()
    elif fallback_title:
        extracted_title = fallback_title.strip()

    cedict = load_cedict()
    raw_tokens = _segment_cedict_longest_match(cleaned_context, cedict)

    # Deduplicate and filter single-char / trivial HSK-1-2 / function stop words
    seen: set[str] = set()
    filtered_tokens: list[tuple[int, str, dict[str, Any], float]] = []

    for pos, tok in enumerate(raw_tokens):
        if tok in seen:
            continue
        seen.add(tok)

        # Drop single-character words
        if len(tok) < 2:
            continue

        # Drop pure function-character combinations and curated HSK-1–2 stop words
        if tok in TRIVIAL_STOP_WORDS:
            continue
        if all(ch in FUNCTION_CHARS for ch in tok):
            continue

        entries = cedict.get(tok, [])
        if not entries or all(e.get("isSurname") for e in entries):
            continue

        primary = _choose_primary_cedict_entry(entries)
        if primary is None or not primary.get("definitions"):
            continue

        zipf = round(wordfreq.zipf_frequency(tok, "zh"), 2)
        if len(tok) == 2 and zipf >= ULTRA_COMMON_ZIPF_THRESHOLD:
            continue

        filtered_tokens.append((pos, tok, primary, zipf))

    # Query which candidates already exist in active deck
    in_deck_ids: set[str] = set()
    if filtered_tokens:
        tok_words = [t[1] for t in filtered_tokens]
        placeholders = ",".join("?" for _ in tok_words)
        cur = await conn.execute(
            f"SELECT id FROM words WHERE archived = 0 AND id IN ({placeholders})",
            tuple(tok_words),
        )
        in_deck_ids = {str(r["id"]) for r in await cur.fetchall()}

    # Sort by learner value:
    # 1. Unseen words first (`inDeck == False` before `True`)
    # 2. Lower `wordfreq` Zipf with mild boost for 3-4+ char compounds/idioms
    # 3. Longer compounds before shorter ones on ties
    # 4. Earlier appearance in sentence
    def _sort_key(item: tuple[int, str, dict[str, Any], float]) -> tuple[Any, ...]:
        pos, tok, _primary, zipf = item
        in_deck = tok in in_deck_ids
        # Treat zipf==0.0 (unattested rare compound) as very low frequency (1.5)
        eff_zipf = zipf if zipf > 0.0 else 1.5
        length_bonus = 0.4 if len(tok) >= 4 else (0.15 if len(tok) == 3 else 0.0)
        return (1 if in_deck else 0, round(eff_zipf - length_bonus, 3), -len(tok), pos)

    filtered_tokens.sort(key=_sort_key)

    candidates: list[dict[str, Any]] = []
    for _pos, tok, primary, zipf in filtered_tokens[:max_candidates]:
        gloss = "; ".join((primary.get("definitions") or [])[:3])
        if len(gloss) > 120:
            gloss = gloss[:117].rstrip() + "..."
        candidates.append(
            {
                "word": tok,
                "pinyin": primary.get("pinyin") or get_pinyin_data(tok)["pinyin"],
                "gloss": gloss,
                "inDeck": tok in in_deck_ids,
                "zipf": zipf,
            }
        )

    choice_labels = [
        f"{c['word']} ({c['pinyin']}) — {c['gloss']}" + (" [in deck]" if c["inDeck"] else "")
        for c in candidates
    ]
    choice_labels.append("Type custom word…")

    return {
        "needsWordSelection": True,
        "cleanedContext": cleaned_context,
        "extractedTitle": extracted_title,
        "candidates": candidates,
        "choiceLabels": choice_labels,
    }


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def _format_notification_text(
    word_id: str,
    pinyin: str,
    dict_info: dict[str, Any],
    meaning: str,
    encounter_count: int,
    *,
    duplicate_context: bool = False,
) -> str:
    gloss = ""
    entries = dict_info.get("entries") or []
    if entries and isinstance(entries[0], dict):
        defs = entries[0].get("definitions") or []
        if defs:
            gloss = "; ".join(str(d) for d in defs[:2])
    if not gloss and meaning:
        gloss = meaning
    if len(gloss) > 80:
        gloss = gloss[:77].rstrip() + "..."

    prefix = "Already saved" if duplicate_context else "Saved"
    head = f"{prefix} {word_id} ({pinyin})" if pinyin else f"{prefix} {word_id}"
    body = f"{head} — {gloss}" if gloss else head
    if encounter_count > 1:
        body = f"{body} [{encounter_count}×]"
    return body


async def _await_enrichment_bounded(
    word_id: str,
    context_id: int,
    *,
    wait_word: bool,
    wait_context: bool,
    db_path: Path | None = None,
    timeout_seconds: float = WAIT_FOR_ENRICHMENT_TIMEOUT_SECONDS,
) -> None:
    """Wait up to `timeout_seconds` for word/context Gemini enrichment, falling back gracefully."""
    settings = get_settings()
    if not settings.gemini_configured:
        return

    if not is_enrichment_worker_active():
        # Worker loop not running (e.g., unit tests or one-shot invocation): run inline bounded
        try:
            await asyncio.wait_for(
                run_enrichment_once(word_ids=[word_id], db_path=db_path),
                timeout=timeout_seconds,
            )
        except (asyncio.TimeoutError, Exception) as exc:
            logger.debug("waitForEnrichment inline fallback for %s: %s", word_id, exc)
        return

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        async with get_read_conn(db_path) as conn:
            word_done = True
            ctx_done = True
            if wait_word:
                w_cur = await conn.execute(
                    "SELECT enrichment_status FROM words WHERE id = ?",
                    (word_id,),
                )
                w_row = await w_cur.fetchone()
                word_done = w_row is not None and w_row["enrichment_status"] in ("ready", "failed")
            if wait_context:
                c_cur = await conn.execute(
                    "SELECT context_enrichment_status FROM word_contexts WHERE id = ?",
                    (context_id,),
                )
                c_row = await c_cur.fetchone()
                ctx_done = c_row is not None and c_row["context_enrichment_status"] in (
                    "ready",
                    "failed",
                )
        if word_done and ctx_done:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(WAIT_FOR_ENRICHMENT_POLL_SECONDS, remaining))


async def capture_text_word(
    *,
    word: str | None = None,
    context: str | None = None,
    source_type: str = "text",
    source_title: str | None = None,
    source_author: str | None = None,
    source_url: str | None = None,
    extract_candidates: bool = False,
    wait_for_enrichment: bool = False,
    db_path: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Capture a Chinese word or extract ranked sentence candidates (SPEC §5.4).

    Returns `(http_status_code, response_payload)`.
    """
    st = (source_type or "text").strip().lower()
    if st not in ("text", "manual"):
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "sourceType must be 'text' or 'manual'.",
            {"field": "sourceType"},
        )

    clean_url = validate_source_url(source_url)

    raw_context_str = (context or "").strip()
    raw_word_input = (word or "").strip()

    # Branch 0: Bare X/Twitter status URL shared from iPhone X app -> resolve tweet text
    x_fallback_title: str | None = None
    if not raw_word_input and raw_context_str:
        tweet_id = extract_x_tweet_id(raw_context_str)
        if tweet_id is not None:
            tweet_text, x_title, x_url = await fetch_x_tweet_text(tweet_id)
            raw_context_str = tweet_text
            x_fallback_title = x_title
            if not clean_url:
                clean_url = x_url
            if not source_title or source_title.strip() in ("", "Apple Shortcut", "iOS Capture", "Mac Capture"):
                source_title = x_title

    stripped_context, extracted_title = strip_quote_boilerplate(raw_context_str)
    if not extracted_title and x_fallback_title:
        extracted_title = x_fallback_title

    # Branch 1: Sentence-only candidate extraction
    stripped_cjk_len = len(extract_cjk_chars(stripped_context))
    if extract_candidates or (not raw_word_input and stripped_cjk_len > 6):
        async with get_read_conn(db_path) as rconn:
            payload = await extract_text_candidates(
                rconn,
                raw_context_str,
                fallback_title=x_fallback_title,
            )
        return (200, payload)

    # Branch 1b: Short raw text passed only in `context` (1..6 CJK chars, e.g. Apple Shortcut)
    if not raw_word_input and 1 <= stripped_cjk_len <= 6:
        raw_word_input = stripped_context
        stripped_context = ""

    # Branch 2: Direct word capture
    if not raw_word_input or not extract_cjk_chars(raw_word_input):
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "Word must contain at least one Chinese character.",
            {"field": "word"},
        )

    matched_surface = raw_word_input.strip(_STRIP_PUNCT_CHARS) or raw_word_input
    word_id = normalize_word(raw_word_input)
    if not word_id or not extract_cjk_chars(word_id):
        raise ApiError(
            422,
            "VALIDATION_ERROR",
            "Word must contain at least one Chinese character.",
            {"field": "word"},
        )

    norm_context = normalize_text(stripped_context)
    ctx_parts = split_context_around_word(norm_context, word_id)
    prev_ctx = ctx_parts["prev"]
    next_ctx = ctx_parts["next"]
    full_ctx = ctx_parts["full"]

    final_source_title = (source_title or "").strip()
    if not final_source_title:
        if extracted_title:
            final_source_title = extracted_title
        elif clean_url:
            final_source_title = urlsplit(clean_url).netloc or "Web Capture"
        else:
            final_source_title = "Manual Entry" if st == "manual" else "Text Capture"

    final_source_author = (source_author or "").strip() or None
    if not final_source_author and clean_url:
        final_source_author = urlsplit(clean_url).netloc or None

    dedup_hash = compute_dedup_hash(
        st,
        word_id,
        final_source_title,
        full_ctx,
        source_url=clean_url,
    )

    word_was_new = False
    unarchived = False
    created = False
    duplicate_context = False
    needs_word_enrichment = False
    needs_context_enrichment = False
    context_id = 0

    ts = now_ms()
    async with write_transaction(db_path) as wconn:
        w_cur = await wconn.execute("SELECT * FROM words WHERE id = ?", (word_id,))
        existing = await w_cur.fetchone()

        if existing is None:
            prov = compute_provisional_word_fields(word_id)
            seq = await next_word_seq(wconn)
            await wconn.execute(
                "INSERT INTO words "
                "(id, word, seq, pinyin, syllables_json, zipf, char_zipf, "
                " priority_score, priority_tier, score_breakdown_json, "
                " dictionary_json, enrichment_status, archived, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)",
                (
                    word_id,
                    word_id,
                    seq,
                    prov["pinyin"],
                    prov["syllables_json"],
                    prov["zipf"],
                    prov["char_zipf"],
                    prov["priority_score"],
                    prov["priority_tier"],
                    prov["score_breakdown_json"],
                    prov["dictionary_json"],
                    ts,
                    ts,
                ),
            )
            word_was_new = True
            needs_word_enrichment = True
            word_enrichment_status = "pending"
            existing_primary_ctx_id: int | None = None
        else:
            word_enrichment_status = str(existing["enrichment_status"])
            existing_primary_ctx_id = existing["primary_context_id"]
            if int(existing["archived"]) == 1:
                await wconn.execute(
                    "UPDATE words SET archived = 0, updated_at = ? WHERE id = ?",
                    (ts, word_id),
                )
                unarchived = True
            if word_enrichment_status in ("pending", "failed"):
                needs_word_enrichment = True

        # Check encounter dedup_hash
        dup_cur = await wconn.execute(
            "SELECT id FROM word_contexts WHERE dedup_hash = ?",
            (dedup_hash,),
        )
        dup_row = await dup_cur.fetchone()
        if dup_row is not None:
            context_id = int(dup_row["id"])
            duplicate_context = True
            created = False
        else:
            ctx_enrich_status = (
                "pending"
                if (
                    not word_was_new
                    and word_enrichment_status == "ready"
                    and bool(full_ctx.strip())
                )
                else "ready"
            )
            if ctx_enrich_status == "pending":
                needs_context_enrichment = True

            ins_cur = await wconn.execute(
                "INSERT INTO word_contexts "
                "(word_id, source_type, source_title, source_author, source_url, "
                " prev_context, matched_text, next_context, full_context, "
                " context_enrichment_status, dedup_hash, captured_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    word_id,
                    st,
                    final_source_title,
                    final_source_author,
                    clean_url,
                    prev_ctx,
                    matched_surface,
                    next_ctx,
                    full_ctx,
                    ctx_enrich_status,
                    dedup_hash,
                    ts,
                ),
            )
            context_id = int(ins_cur.lastrowid)
            created = True
            duplicate_context = False

            # Set primary_context_id if missing, or upgrade from empty-context primary to non-empty
            promote_primary = existing_primary_ctx_id is None
            if not promote_primary and full_ctx.strip():
                p_cur = await wconn.execute(
                    "SELECT full_context FROM word_contexts WHERE id = ?",
                    (existing_primary_ctx_id,),
                )
                p_row = await p_cur.fetchone()
                if p_row is None or not str(p_row["full_context"] or "").strip():
                    promote_primary = True

            if promote_primary:
                await wconn.execute(
                    "UPDATE words SET primary_context_id = ?, updated_at = ? WHERE id = ?",
                    (context_id, ts, word_id),
                )
            else:
                await wconn.execute(
                    "UPDATE words SET updated_at = ? WHERE id = ?",
                    (ts, word_id),
                )

        if word_was_new or unarchived or created:
            await recompute_all_rankings(wconn)
            await increment_dataset_version(wconn)

        w_after_cur = await wconn.execute("SELECT * FROM words WHERE id = ?", (word_id,))
        word_row = dict(await w_after_cur.fetchone())
        cnt_cur = await wconn.execute(
            "SELECT COUNT(*) AS cnt FROM word_contexts WHERE word_id = ?",
            (word_id,),
        )
        encounter_count = int((await cnt_cur.fetchone())["cnt"])

    # Trigger background enrichment outside the write transaction
    if needs_word_enrichment or needs_context_enrichment:
        enqueue_enrichment()
        if wait_for_enrichment:
            await _await_enrichment_bounded(
                word_id,
                context_id,
                wait_word=needs_word_enrichment,
                wait_context=needs_context_enrichment,
                db_path=db_path,
            )
            async with get_read_conn(db_path) as rconn:
                w_re = await rconn.execute("SELECT * FROM words WHERE id = ?", (word_id,))
                refreshed = await w_re.fetchone()
                if refreshed is not None:
                    word_row = dict(refreshed)

    dict_info = _safe_json_loads(
        word_row.get("dictionary_json"),
        {"source": "CC-CEDICT", "exactMatch": False, "entries": []},
    )
    syllables = _safe_json_loads(word_row.get("syllables_json"), [])
    notification_text = _format_notification_text(
        word_id,
        str(word_row.get("pinyin") or ""),
        dict_info,
        str(word_row.get("meaning") or ""),
        encounter_count,
        duplicate_context=duplicate_context,
    )

    response_payload: dict[str, Any] = {
        "created": created,
        "duplicateContext": duplicate_context,
        "word": {
            "id": word_row["id"],
            "word": word_row["word"],
            "pinyin": word_row["pinyin"] or "",
            "syllables": syllables,
            "dictionary": dict_info,
            "meaning": word_row["meaning"] or "",
            "contextMeaning": word_row["context_meaning"] or "",
            "priorityTier": int(word_row["priority_tier"] or 3),
            "priorityScore": float(word_row["priority_score"] or 0.0),
            "enrichmentStatus": word_row["enrichment_status"],
            "encounterCount": encounter_count,
        },
        "contextId": context_id,
        "notificationText": notification_text,
    }
    return (201 if created else 200, response_payload)
