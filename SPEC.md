# 墨词 MoCi — Product & Engineering Specification

> **Status:** Approved v1.2 (Phase 2 Complete — Backend, PWA, Native KOReader Plugin & Study Digest EPUB)  
> **Scope:** Simplified Chinese vocabulary capture, enrichment, clustering, and mastery across Kobo KOReader, iPhone (iOS), and Mac/Desktop.  
> **Non-Goal:** Text-to-speech (TTS) audio playback and Bilibili integration are explicitly out of scope.

---

## 1. Overview & Goals

**墨词 MoCi** is a single-user, priority-first, cluster-aware Simplified Chinese vocabulary studio. It automatically aggregates words encountered across e-books (Kobo KOReader), web/text reading (iPhone & Mac), and YouTube videos, enriches every word with both official dictionary entries and context-specific LLM explanations, groups related words to prevent confusion, and schedules reviews via FSRS-inspired spaced repetition.

### Core Product Goals
1. **Zero-friction multi-source capture (<5s):** Save a word from Kobo KOReader, iPhone apps/Safari, Mac browser/apps, or a YouTube video in 1–2 taps without manually copying definitions or sentences.
2. **Priority-first learning:** Rank words transparently (0–100 across 4 tiers) by real-world corpus frequency (`wordfreq` Zipf), practical utility/HSK 3.0 level (including modern spoken/video expressions), and shared-morpheme leverage across the user's personal deck—so high-value words are mastered before niche genre jargon.
3. **Dual definitions on every card:** Always pair authoritative **CC-CEDICT** dictionary entries (exact match or component fallback, Traditional form when different, measure words) with a concise **Gemini LLM contextual explanation** tailored to the user's exact captured sentence, plus collocation/usage notes and near-synonym contrasts.
4. **Dual clustering to prevent interference:** Combine dynamic **semantic & near-synonym clusters** (with explicit English contrast guides for confusable pairs like `犀利 vs 锋利`, `鸟瞰 vs 俯瞰`, `贪污 vs 挪用`) with deterministic **shared-character morpheme families** (separating productive content characters like `重`, `沉`, `直`, `裁` from structural/function characters).
5. **Multi-context & polyphone-aware encounters:** A single canonical Simplified headword can accumulate multiple real-world encounters across Kobo books, web articles, and clickable timestamped YouTube moments—each with its own contextual explanation and polyphone reading when needed—without duplicating cards or resetting spaced-repetition progress.
6. **Three first-class surfaces with shared SRS state:**
   - **iPhone (iOS):** Responsive mobile web + installable PWA + iOS Share Sheet / Clipboard Shortcut.
   - **Mac / Desktop:** Responsive desktop web + installable PWA (Safari Add to Dock / Chrome Install App) + macOS Services Shortcut + browser bookmarklet + keyboard shortcuts (`Space`, `1`–`4`).
   - **Kobo E-Ink (Native KOReader Plugin + Browser):** Primary study & direct-sync surface via the native offline-first KOReader Lua plugin (`moci.koplugin` — local FSRS flashcards, cluster browsing, Study Digest EPUB download/open, and 1-tap direct `POST /api/sync/kobo-words` sync, making Dropbox optional), alongside the optional `?eink=1` Kobo web browser mode with strict `#000`/`#FFF` contrast, 2px crisp borders, zero animations/shadows, superscript tone numbers (`shā¹ zhù⁴`), explicit pagination, and Kobo-compatible HTML cookie login.

### Confirmed Product Decisions
- **Hosting & Portability:** Self-hosted on Home Mac/Server behind **Tailscale Funnel or Cloudflare Tunnel** (residential IP, $0/mo, avoids YouTube datacenter IP blocks). Packaged as a portable single-container Docker app + single SQLite volume so migrating to Fly.io or a VPS later requires zero code or schema changes.
- **No Repeat-Encounter Priority Bonus:** Keep the 0–100 priority score purely corpus frequency + HSK/utility + morpheme leverage; surface repeat encounters across sources via a `Seen 2+×` badge and filter (with KOReader's upstream single-row SQLite limitation noted in §4.2).
- **KOReader Review History:** Informational metadata only—do **not** migrate KOReader `review_count`/`streak_count` into MoCi `srs_state`.
- **Video Scope:** **YouTube only** (Bilibili explicitly excluded).
- **Build Sequence (End-to-End Vertical Slices):**
  1. **Phase 2 (Complete):** Complete end-to-end Kobo application first (FastAPI + SQLite, shared SRS, Gemini enrichment, native offline-first `moci.koplugin` + direct `POST /api/sync/kobo-words` sync making Dropbox optional, Study Digest EPUB via `GET /api/digest.epub`, optional Dropbox KOReader sync, PWA + Kobo E-Ink `?eink=1` UX, auth, Docker + tunnel deployment, automated backups).
  2. **Phase 3:** Add Mobile & Desktop Text Capture on top and verify end-to-end (Apple Shortcut, Bookmarklet, `/api/capture/text`, multi-context UI).
  3. **Phase 4:** Add YouTube Video Capture last and verify end-to-end (`/api/capture/video`, captions + pinyin matching, clickable timestamp deep-links).

### Explicit Non-Goals
- **No TTS audio or pronunciation playback** (no Web Speech API, no audio synthesis, no audio storage).
- **No Bilibili support** (video capture targets YouTube only).
- **No multi-tenant accounts, social features, or OAuth flows** (single-user personal tool; Kobo's browser cannot reliably complete OAuth popups or Passkeys).
- **No full-ebook reader or OCR screenshot pipeline** (KOReader sync, text selection, and YouTube captions cover capture).

---

## 2. Current Phase 1 Baseline

Phase 1 is a working static prototype built directly from a local copy of KOReader's `vocabulary_builder.sqlite3`.

### Verified Repository Inventory
| Component | Path | Current Role |
|---|---|---|
| Deterministic Pipeline | `pipeline/process_vocab.py` | Parses `vocabulary_builder.sqlite3` + `data/cedict_ts.u8` + `pipeline/enrichments.json` + `pipeline/clusters_meta.json`; computes pinyin, CC-CEDICT entries, priority scores/tiers, morpheme clusters, and `studyOrder`; emits `data/vocab_data.json` & `web/public/vocab_data.json`. |
| LLM Enrichment & Splitting | `pipeline/enrich_llm.py` | Incremental enrichment via Gemini API (`gemini-helium`, `thinkingLevel: "low"`) with failover chain, dynamic cluster spawning, `--auto-split` (>35 words), and `--smoke-test`. |
| Enriched Metadata | `pipeline/enrichments.json`, `pipeline/clusters_meta.json` | Cached per-word LLM enrichments and semantic cluster metadata + contrast guides. |
| Frontend App | `web/src/` (`App.tsx`, `types.ts`, `lib/srs.ts`, `lib/studyQueue.ts`, `lib/pinyin.tsx`, `components/*`, `styles.css`) | React 19 + TypeScript + Vite SPA with `StudyView`, `ClustersView`, `PriorityListView`, `StatsView`, `WordModal`, and `html[data-eink="true"]` E-Ink styling. |
| Config Template | `.env.example` | Documents `GEMINI_*`, `DROPBOX_*`, and legacy `WEBDAV_*` variables. |

### Verified Phase 1 Dataset Snapshot
- **Total words:** 349 Simplified Chinese words across 9 Kobo sources (`时光尽头 (The Size of Time)` = 270; 5 issues of `科技爱好者周刊` = 65; 2 issues of `BBC 中文` = 13; `央视网精选` = 1).
- **Enrichment coverage:** 349 / 349 LLM-enriched; 347 / 349 exact CC-CEDICT matches (2 component-fallback decompositions).
- **Clusters:** 18 semantic clusters (including `nature-science` already auto-split into `nature-geography-biology`, `physics-matter-cosmos`, and `science-tech-math`) and 120 shared-character morpheme families (107 content morphemes + 13 function-character families).
- **Tier distribution:** Tier 1 = 44, Tier 2 = 156, Tier 3 = 111, Tier 4 = 38.
- **KOReader history:** 14 words previously reviewed inside KOReader (kept informational only).

### Phase 1 Limitations Addressed by Phases 2–4
1. **Manual, Kobo-only ingestion:** Requires manually copying `vocabulary_builder.sqlite3` and running Python scripts locally.
2. **Single context per word:** Static JSON stores one `book` and one `{prev, next, full}` context per word.
3. **Browser-isolated SRS state:** `moci_srs_v1` lives only in `localStorage`; reviewing on iPhone does not update Mac or Kobo.
4. **Static JSON delivery:** Adding a word requires regenerating and reloading the entire static bundle.
5. **No PWA installability, auth, or remote HTTPS access.**

---

## 3. System Architecture

MoCi runs as a lightweight **single-process Python backend (`FastAPI + SQLite`)** serving both the REST API (`/api/*`) and the built React/Vite frontend (`web/dist`), with in-process async background workers for LLM enrichment and optional scheduled Dropbox sync.

```mermaid
flowchart LR
    subgraph Capture["Capture Surfaces (Phased)"]
        KoboPlugin["Phase 2: Kobo KOReader<br/>moci.koplugin (Direct Push · Primary)"]
        KoboDropbox["Phase 2: Kobo KOReader<br/>(Dropbox Cloud Sync · Optional)"]
        Shortcut["Phase 3: iPhone & Mac<br/>Apple Shortcut"]
        Bookmarklet["Phase 3: Desktop Browser<br/>Bookmarklet (/capture)"]
        InApp["Phase 3: Web App<br/>+ Add Word Modal"]
        Video["Phase 4: iPhone & Mac<br/>YouTube URL"]
    end

    subgraph Backend["MoCi Container (FastAPI --workers 1 + SQLite WAL)"]
        API["REST API (/api/*)<br/>Auth · Dataset · SRS · Sync · Digest EPUB · Capture"]
        DB[("moci.sqlite3<br/>words · word_contexts<br/>semantic_clusters · srs_state<br/>review_logs · sync_runs · app_meta")]
        EnrichWorker["Async Enrichment Worker<br/>CC-CEDICT · OpenCC · wordfreq · pypinyin<br/>Gemini Failover Chain"]
        DropboxSync["Dropbox Delta Importer (Optional)<br/>Scheduled (15m) + On-Demand"]
        VideoPipe["Phase 4: YouTube Transcript Pipeline<br/>oEmbed · youtube-transcript-api<br/>OpenCC + Pinyin Fuzzy Matcher"]
    end

    subgraph Clients["Study Surfaces (Shared SRS over HTTPS)"]
        KoboNative["Kobo KOReader Plugin (Primary)<br/>moci.koplugin · Offline FSRS & EPUB"]
        IOS["iPhone PWA"]
        Mac["Mac / Desktop PWA"]
        KoboWeb["Kobo E-Ink Browser (Optional)<br/>(?eink=1)"]
    end

    KoboPlugin -->|"POST /api/sync/kobo-words (Bearer)"| API
    KoboDropbox -->|"vocabulary_builder.sqlite3"| DropboxSync
    DropboxSync --> DB
    Shortcut -->|"Bearer Token"| API
    Bookmarklet -->|"Cookie / Popup"| API
    InApp --> API
    Video --> VideoPipe
    VideoPipe --> API

    API <--> DB
    API -->|"enqueue pending"| EnrichWorker
    EnrichWorker <--> DB

    KoboNative <-->|"HTTPS + Bearer · Offline Queue"| API
    IOS <-->|"HTTPS + Cookie"| API
    Mac <-->|"HTTPS + Cookie"| API
    KoboWeb <-->|"HTTPS + Cookie"| API
```

### Key Architectural & Concurrency Decisions
- **Single-Worker Process Mandate (`uvicorn --workers 1`):** Because the in-process `asyncio.Lock`, rate limiter, enrichment worker, and Dropbox sync scheduler share process memory and serialize writes to SQLite, local and containerized deployments **MUST** run strictly with `--workers 1`. For a single-user personal app with a few thousand words, one async worker handles concurrent requests cleanly with zero duplicate background jobs or cross-process lock contention.
- **SQLite WAL + Non-Blocking I/O:**
  - Every connection sets `PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL; PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;`.
  - All write transactions explicitly acquire an in-process `asyncio.Lock` and begin with **`BEGIN IMMEDIATE`** (avoiding Python `sqlite3`'s default deferred `BEGIN`, which can fail immediately with `SQLITE_BUSY` on write-lock upgrade regardless of `busy_timeout`).
  - Database queries use `aiosqlite` (or `asyncio.to_thread`), and outbound HTTP / Dropbox / Gemini / YouTube calls run asynchronously (`httpx.AsyncClient` or `asyncio.to_thread`) so background jobs never stall the FastAPI event loop.
- **Crash Recovery on Startup:** Inside FastAPI's lifespan startup hook, before starting background workers:
  1. Reset any `words.enrichment_status = 'enriching'` and `word_contexts.context_enrichment_status = 'enriching'` back to `'pending'`.
  2. Mark any stale `sync_runs.status = 'running'` rows as `'failed'` (`error_message = 'Interrupted by server restart'`).
- **Immediate Persistence, Async Enrichment:** Captures and sync imports synchronously normalize words (via OpenCC + CC-CEDICT), run local CC-CEDICT + `pypinyin` + `wordfreq` provisional scoring, and persist the word + context in `<150ms` (`enrichment_status = 'pending'`). An in-process background worker immediately enriches pending words/contexts via Gemini and recomputes rankings/morpheme clusters. Callers may optionally pass `waitForEnrichment: true` (bounded 8s wait) if they want the LLM gloss inline, falling back gracefully to CC-CEDICT on timeout.
- **Unified Origin Serving & Easy Cloud Portability:**
  - In development, Vite (`:5173`) proxies `/api/*` to FastAPI (`:8000`).
  - In deployment, a single multi-stage `Dockerfile` builds `web/dist` and runs FastAPI serving both static assets and `/api/*` from one origin, storing all persistent state in a single mounted `/data` directory (`moci.sqlite3`, `cedict_ts.u8`, `/data/backups/`).
  - **Home Hosting → Cloud Migration Path:** Start on a Home Mac/Server exposed via **Tailscale Funnel** or **Cloudflare Tunnel** (giving public HTTPS for iPhone, Mac, and Kobo at $0/mo using a residential IP). Migrating later to Fly.io, Railway, or a VPS requires **zero code or schema changes**: copy `/data/moci.sqlite3` and `.env`, deploy the same Docker image, point your domain/Shortcut URL to the new host, and (only if YouTube blocks the datacenter IP) optionally set `YOUTUBE_PROXY_URL`.
- **Direct KOReader Plugin Sync (Primary) + Optional Dropbox Sync:** `moci.koplugin` reads KOReader's local `vocabulary_builder.sqlite3` strictly read-only on the Kobo and pushes directly to `POST /api/sync/kobo-words` alongside offline FSRS review replay and deck/EPUB downloads—making third-party Dropbox accounts **optional rather than required**. For users who also want unattended background sync without tapping Sync in the plugin, KOReader's built-in Dropbox Cloud Sync remains supported (avoiding WebDAV protocol/auth quirks across Kobo firmware versions and using `content_hash` for zero-bandwidth no-op polling).

---

## 4. SQLite Data Model

The canonical database (`/data/moci.sqlite3`) is designed from Day 1 (Phase 2) to separate **canonical Simplified words** (`words`) from **multi-source encounters** (`word_contexts`), ensuring a word encountered in a Kobo book, a web article, and a YouTube video shares one flashcard, one FSRS schedule, and multiple browsable, polyphone-aware contexts without future schema rewrites.

### 4.1 Schema DDL

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

-- 0. Monotonic application metadata (ETag versioning, schema version, daily quota counters)
CREATE TABLE app_meta (
    key                   TEXT PRIMARY KEY,
    value                 TEXT NOT NULL
);
-- Seed keys: 'schema_version' = '1', 'dataset_version' = '1',
--            'gemini_words_today_date' = 'YYYY-MM-DD', 'gemini_words_today_count' = '0'

-- 1. Semantic & near-synonym clusters (dynamic: supports spawning & splitting)
CREATE TABLE semantic_clusters (
    id                          TEXT PRIMARY KEY,          -- kebab-case ^[a-z0-9][a-z0-9-]{1,48}$
    name                        TEXT NOT NULL,             -- English title
    zh_name                     TEXT NOT NULL,             -- Chinese title (4-7 chars)
    summary                     TEXT NOT NULL DEFAULT '',
    contrast_guides_json        TEXT NOT NULL DEFAULT '[]',-- JSON: [{words: string[], note: string}]
    word_count_at_guide_refresh INTEGER NOT NULL DEFAULT 0,
    is_active                   INTEGER NOT NULL DEFAULT 1,-- 0 when retired after auto-split
    created_at                  INTEGER NOT NULL,          -- epoch ms
    updated_at                  INTEGER NOT NULL
);

-- 2. Canonical vocabulary headwords (one row per Simplified Chinese word)
CREATE TABLE words (
    id                    TEXT PRIMARY KEY,          -- Canonical Simplified word (preserves Phase 1 ID)
    word                  TEXT NOT NULL UNIQUE,      -- Same as id; display headword
    seq                   INTEGER NOT NULL DEFAULT 0,-- Monotonic capture sequence (preserves Phase 1 seq)
    pinyin                TEXT NOT NULL DEFAULT '',  -- Space-separated tone-marked pinyin
    syllables_json        TEXT NOT NULL DEFAULT '[]',-- JSON: [{text, tone}]
    pinyin_override       TEXT,                      -- Space-separated tone3 override, e.g. 'sha1 zhu4'
    pos                   TEXT NOT NULL DEFAULT '',
    meaning               TEXT NOT NULL DEFAULT '',  -- Concise general LLM summary
    context_meaning       TEXT NOT NULL DEFAULT '',  -- LLM explanation for primary context
    usage_note            TEXT NOT NULL DEFAULT '',
    full_expression       TEXT,                      -- Full idiom/compound if fragment/typo
    hsk                   INTEGER NOT NULL DEFAULT 0,-- 0..9 (HSK 3.0)
    usefulness            INTEGER NOT NULL DEFAULT 3,-- 1..5
    register              TEXT NOT NULL DEFAULT 'general',
    zipf                  REAL NOT NULL DEFAULT 0.0,
    char_zipf             REAL NOT NULL DEFAULT 0.0,
    priority_score        REAL NOT NULL DEFAULT 0.0, -- 0..100
    priority_tier         INTEGER NOT NULL DEFAULT 3,-- 1..4
    score_breakdown_json  TEXT NOT NULL DEFAULT '{}',-- {frequency, utility, morphemeLeverage}
    priority_rank         INTEGER NOT NULL DEFAULT 0,
    study_order           INTEGER NOT NULL DEFAULT 0,
    cluster_id            TEXT REFERENCES semantic_clusters(id),
    contrast_words_json   TEXT NOT NULL DEFAULT '[]',-- JSON: string[]
    contrast_note         TEXT NOT NULL DEFAULT '',
    dictionary_json       TEXT NOT NULL DEFAULT '{}',-- Cached CC-CEDICT DictionaryInfo
    primary_context_id    INTEGER,                   -- Soft FK -> word_contexts.id (validated on write)
    enrichment_status     TEXT NOT NULL DEFAULT 'pending'
                          CHECK (enrichment_status IN ('pending','enriching','ready','failed')),
    enrichment_error      TEXT,
    enrichment_attempts   INTEGER NOT NULL DEFAULT 0,-- Auto-retry cap = 3
    next_enrichment_at    INTEGER NOT NULL DEFAULT 0,-- Backoff eligibility timestamp (epoch ms)
    enriched_model        TEXT,
    enriched_at           INTEGER,
    archived              INTEGER NOT NULL DEFAULT 0,
    created_at            INTEGER NOT NULL,
    updated_at            INTEGER NOT NULL
);
CREATE INDEX idx_words_enrichment ON words(enrichment_status, next_enrichment_at) WHERE archived = 0;
CREATE INDEX idx_words_cluster    ON words(cluster_id)        WHERE archived = 0;
CREATE INDEX idx_words_priority   ON words(priority_tier, study_order) WHERE archived = 0;

-- 3. Multi-source encounters / contexts (1..N per word, polyphone-aware)
CREATE TABLE word_contexts (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    word_id                   TEXT NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    source_type               TEXT NOT NULL CHECK (source_type IN ('kobo','text','video','manual')),
    source_title              TEXT NOT NULL,         -- Book title, page title, YouTube title, or 'Manual Entry'
    source_author             TEXT,                  -- Author, channel name, or domain
    source_url                TEXT,                  -- Validated http(s) article URL or YouTube deep-link
    prev_context              TEXT NOT NULL DEFAULT '',
    matched_text              TEXT NOT NULL,         -- Original surface form (may be Traditional)
    next_context              TEXT NOT NULL DEFAULT '',
    full_context              TEXT NOT NULL DEFAULT '', -- Simplified-normalized for clean <mark> highlight
    context_meaning           TEXT,                  -- Per-encounter LLM sense note (mandatory if non-empty sentence)
    pinyin_override           TEXT,                  -- Optional per-encounter polyphone tone3 (inherits words.pinyin if NULL)
    syllables_json            TEXT,                  -- Optional per-encounter syllables JSON (inherits words.syllables if NULL)
    context_enrichment_status TEXT NOT NULL DEFAULT 'ready'
                              CHECK (context_enrichment_status IN ('pending','enriching','ready','failed')),
    video_platform            TEXT CHECK (video_platform IN ('youtube') OR video_platform IS NULL),
    video_id                  TEXT,
    video_timestamp_sec       INTEGER,
    caption_source            TEXT CHECK (caption_source IN ('manual_cc','auto_cc','manual_fallback') OR caption_source IS NULL),
    koreader_create_time      INTEGER,               -- KOReader epoch seconds (informational)
    koreader_review_time      INTEGER,               -- Informational only
    koreader_due_time         INTEGER,               -- Informational only
    koreader_review_count     INTEGER NOT NULL DEFAULT 0, -- Informational only (NOT migrated to MoCi SRS)
    koreader_streak_count     INTEGER NOT NULL DEFAULT 0, -- Informational only
    dedup_hash                TEXT NOT NULL UNIQUE,  -- SHA-256 of normalized encounter identity
    captured_at               INTEGER NOT NULL       -- epoch ms
);
CREATE INDEX idx_contexts_word     ON word_contexts(word_id, captured_at DESC);
CREATE INDEX idx_contexts_source   ON word_contexts(source_type, source_title);
CREATE INDEX idx_contexts_enrich   ON word_contexts(context_enrichment_status) WHERE context_enrichment_status = 'pending';

-- 4. Shared FSRS-inspired SRS state (unreviewed/'new' cards have no row, matching srs.ts)
CREATE TABLE srs_state (
    word_id               TEXT PRIMARY KEY REFERENCES words(id) ON DELETE CASCADE,
    status                TEXT NOT NULL CHECK (status IN ('learning','review','mastered')),
    reps                  INTEGER NOT NULL DEFAULT 0,
    lapses                INTEGER NOT NULL DEFAULT 0,
    stability             REAL NOT NULL DEFAULT 0.0, -- days
    difficulty            REAL NOT NULL DEFAULT 5.0, -- 1..10
    interval_days         REAL NOT NULL DEFAULT 0.0,
    due_at                INTEGER NOT NULL,          -- epoch ms
    last_reviewed_at      INTEGER NOT NULL,          -- epoch ms
    updated_at            INTEGER NOT NULL           -- epoch ms
);
CREATE INDEX idx_srs_due ON srs_state(due_at);

-- 5. Append-only review history (idempotent retries, 1-tap Undo, analytics, FSRS calibration)
CREATE TABLE review_logs (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    client_review_id      TEXT UNIQUE,               -- Optional client UUID for retry idempotency
    word_id               TEXT NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    rating                TEXT NOT NULL CHECK (rating IN ('again','hard','good','easy')),
    reviewed_at           INTEGER NOT NULL,          -- epoch ms
    prev_state_json       TEXT,                      -- Full previous SrsCardState JSON (NULL if card was new) for exact Undo
    new_stability         REAL,
    new_due_at            INTEGER,
    undone_at             INTEGER,                   -- Non-null if reversed via POST /api/srs/undo
    client_surface        TEXT NOT NULL DEFAULT 'unknown'
                          CHECK (client_surface IN ('ios','desktop','kobo','unknown'))
);
CREATE INDEX idx_review_logs_time ON review_logs(reviewed_at DESC);

-- 6. Sync run audit log (Kobo plugin direct push & optional Dropbox KOReader sync)
CREATE TABLE sync_runs (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    source                TEXT NOT NULL,             -- 'kobo_plugin' | 'dropbox_kobo'
    remote_rev            TEXT,                      -- Dropbox rev
    remote_content_hash   TEXT,                      -- Dropbox content_hash for no-op check
    status                TEXT NOT NULL CHECK (status IN ('running','skipped','success','failed')),
    words_added           INTEGER NOT NULL DEFAULT 0,
    contexts_added        INTEGER NOT NULL DEFAULT 0,
    error_message         TEXT,
    started_at            INTEGER NOT NULL,
    finished_at           INTEGER
);
CREATE INDEX idx_sync_runs_latest ON sync_runs(source, started_at DESC);

-- 7. Single-user authentication sessions & API tokens
CREATE TABLE auth_tokens (
    token_hash            TEXT PRIMARY KEY,          -- SHA-256 hex of raw token/cookie value
    kind                  TEXT NOT NULL CHECK (kind IN ('session_cookie','api_token')),
    label                 TEXT NOT NULL,             -- e.g. 'Kobo Libra', 'iOS Shortcut'
    created_at            INTEGER NOT NULL,
    last_used_at          INTEGER,
    expires_at            INTEGER,                   -- NULL for non-expiring revocable API tokens
    revoked_at            INTEGER
);
```

### 4.2 Canonicalization, Multi-Context & KOReader Schema Note
- **Required Traditional → Simplified Normalization (`opencc-python-reimplemented`):**
  1. Strip surrounding whitespace and punctuation (`《》「」【】""''.,!?;:`).
  2. Convert captured headwords and running context sentences using `opencc-python-reimplemented` (`tw2s` config, handling 1-to-many characters like `臺/台`, `發/发`, `後/后`, `裡/里` cleanly; cross-checked against CC-CEDICT's `trad -> simp` index for compound headwords).
  3. Store the canonical Simplified headword as `words.id`, store the Simplified-normalized sentence in `word_contexts.prev_context` / `next_context` / `full_context` (so `<mark>` highlights always match seamlessly on the Simplified-focused flashcard), and preserve the original unmodified surface text in `word_contexts.matched_text`.
- **Deduplication (`dedup_hash`):**
  - Strip tracking query parameters (`utm_*`, `fbclid`, `si`, `feature`, fragments `#...`) from `source_url` before hashing.
  - `kobo`: `sha256("kobo|" + word_id + "|" + source_title + "|" + normalize_ws(full_context))`.
  - `text` / `manual`: `sha256(source_type + "|" + word_id + "|" + (canonical_source_url or source_title) + "|" + normalize_ws(full_context))`.
  - `video`: `sha256("video|" + word_id + "|youtube|" + video_id + "|" + str((video_timestamp_sec or 0) // 5))` (5-second bucket prevents duplicate saves from slightly different tap times on the same line).
- **Multi-Context & Polyphone Handling:**
  - Re-capturing an existing word inserts a new `word_contexts` row (if `dedup_hash` is new) and **never** overwrites existing contexts or resets `srs_state`.
  - When a new encounter with a non-empty sentence is added to an already-enriched word, its `context_enrichment_status` is set to `'pending'` and **mandatory** lightweight per-context LLM enrichment generates `word_contexts.context_meaning` and (only if the word's polyphone pronunciation in this sentence differs from `words.pinyin`, e.g., `地道 dìdao` authentic vs `dìdào` tunnel, `行 xíng/háng`, `大意 dàyi/dàyì`, `便宜 piányi/biànyí`) sets `word_contexts.pinyin_override` and `syllables_json`.
  - `words.primary_context_id` defaults to the first captured context with non-empty `full_context`. Updating via `PATCH /api/words/{word_id}` validates ownership (`WHERE id = ? AND word_id = ?`). If the primary context is deleted via `DELETE /api/contexts/{id}`, the server atomically promotes the oldest remaining non-empty context (or newest remaining context, else `NULL`); `/api/dataset` applies the same deterministic fallback.
- **Note on KOReader's Upstream `vocabulary_builder.sqlite3` Limitation:**
  - MoCi's own `moci.sqlite3` (`word_contexts` table) supports unlimited multi-source encounters for the same word across Kobo, Mobile/Web text, and YouTube—and surfaces them via the `Seen 2+×` badge and context switcher.
  - However, KOReader's upstream `vocabulary_builder.sqlite3` defines `PRIMARY KEY("word")` (`word TEXT NOT NULL UNIQUE`) on its `vocabulary` table, meaning **KOReader itself only stores a single row/book/context per word**. If you look up the same word in a second Kobo book, KOReader does not record both Kobo encounters in its SQLite file (unless KOReader overwrites the row between MoCi syncs—in which case MoCi's additive `dedup_hash` import *will* preserve both the old and new Kobo contexts!). Fully capturing multiple encounters *within Kobo between syncs* would require a future upstream KOReader Vocabulary Builder schema/plugin change.
- **Archive & Resurrection Policy:**
  - **User-initiated capture (`/api/capture/text`, `/api/capture/video`):** If `word_id` already exists with `archived = 1`, explicitly un-archive (`archived = 0`) and append the new context.
  - **Kobo sync (`POST /api/sync/kobo-words` and optional `POST /api/sync/dropbox`):** Strictly **additive-only** (deleting a word inside KOReader never deletes or archives it in MoCi) AND **skips words where `archived = 1`** so intentionally archived Kobo words do not resurrect on subsequent syncs.
- **Monotonic `dataset_version`:** Every write transaction that mutates `words`, `word_contexts`, or `semantic_clusters` increments `app_meta['dataset_version']` inside the same `BEGIN IMMEDIATE` transaction, powering exact `ETag` caching on `GET /api/dataset`.

### 4.3 Phase 1 Data Migration
- **Server-side one-time migration (`backend/migrate_phase1.py`):**
  - Imports all 18 clusters from `pipeline/clusters_meta.json`, all 349 rows from `vocabulary_builder.sqlite3`, and all 349 enrichments from `pipeline/enrichments.json` into `moci.sqlite3` with `enrichment_status = 'ready'` and `context_enrichment_status = 'ready'` (zero Gemini calls).
  - Preserves `words.seq` (1..349) and converts KOReader epoch seconds (`create_time`) to epoch ms (`create_time * 1000`) for `words.created_at` and `word_contexts.captured_at`.
  - **Does NOT migrate `koreader.reviewCount` / `streakCount` into `srs_state`**—keeps them strictly as informational metadata columns on `word_contexts` (all 349 words start clean in MoCi SRS unless migrated from Phase 1 browser `localStorage`).
  - Computes `priority_score`, `priority_tier`, `priority_rank`, and `study_order` and verifies parity (`±0.1`) with Phase 1 `data/vocab_data.json`.
- **Client-side SRS migration:** On first load against the backend, if `localStorage['moci_srs_v1']` contains cards not yet on the server, the web app uploads them via `PUT /api/srs` (`mode: "merge"`), displays a confirmation toast (`"Synced N local reviews to MoCi"`), and sets `localStorage['moci_srs_migrated_v1'] = '1'`.

---

## 5. API Contract

All endpoints live under `/api/*`, speak UTF-8 JSON (except `POST /api/auth/login`, which also accepts HTML form encoding for Kobo), and return a consistent error envelope on failure:

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Word must contain at least one Chinese character.",
    "details": { "field": "word" }
  }
}
```

Standard HTTP statuses: `200 OK`, `201 Created`, `303 See Other`, `304 Not Modified`, `400 Bad Request`, `401 Unauthorized`, `404 Not Found`, `409 Conflict`, `422 Unprocessable Entity`, `429 Too Many Requests`, `502 Bad Gateway`, `503 Service Unavailable`.

### 5.1 Health, Dataset & Word Management Endpoints (Phase 2)

#### `GET /api/health`
Unauthenticated readiness check (no secrets or user content):
```json
{
  "status": "ok",
  "db": "ok",
  "cedictEntries": 124102,
  "totalWords": 356,
  "pendingEnrichments": 2,
  "failedEnrichments": 0,
  "lastDropboxSync": {
    "status": "success",
    "finishedAt": 1766894400000,
    "wordsAdded": 3
  }
}
```

#### `GET /api/dataset`
Returns the compiled `VocabDataset` payload with `ETag: "v{dataset_version}"` and `If-None-Match` → `304 Not Modified` support.

Extends the Phase 1 `VocabWord` TypeScript interface backward-compatibly:
- Retains `id`, `seq`, `book` (primary context's `sourceTitle`), `context` (primary context's `{prev, next, full}`), and `koreader` (informational metadata from latest Kobo encounter, or zeroed default if non-Kobo).
- Adds to `VocabWord`:
  - `contexts: WordEncounter[]` (primary context first, then newest first; each contains `id`, `sourceType`, `sourceTitle`, `sourceAuthor`, `sourceUrl`, `prev`, `matchedText`, `next`, `full`, `contextMeaning`, `pinyin`, `syllables`, `contextEnrichmentStatus`, `videoPlatform`, `videoTimestampSec`, `captionSource`, `capturedAt`).
  - `encounterCount: number`
  - `sourceTypes: ('kobo' | 'text' | 'video' | 'manual')[]`
  - `enrichmentStatus: 'pending' | 'enriching' | 'ready' | 'failed'`
  - `enrichmentError: string | null`
  - `primaryContextId: number | null`
  - `createdAt: number` (epoch ms — powers `"Recently Captured (7d)"` scope)
- Adds `sources: SourceMeta[]` (`{ sourceType, name, count }`) alongside legacy `books` and filters `semanticClusters[].contrastGuides` so archived/deleted words never appear as dead chips.

#### `PATCH /api/words/{word_id}` & `DELETE /api/words/{word_id}`
Edits word-level overrides (`primaryContextId` ownership-validated, `pinyinOverride`, `usageNote`, `archived`) or soft-archives (`?hard=true` for hard delete).

#### `PATCH /api/contexts/{context_id}` & `DELETE /api/contexts/{context_id}`
Allows fixing a bad scraped context, timestamp, or source title—or deleting an unwanted encounter—without archiving the word or losing its SRS history. If the deleted context was `words.primary_context_id`, the server automatically promotes the next best context in the same transaction.

---

### 5.2 Shared SRS Endpoints (Phase 2)

#### `GET /api/srs`
Returns all `srs_state` rows in `SrsStore` shape plus `serverTime` and `reviewedToday` / `newStudiedToday` counts.

#### `POST /api/srs/review`
Records a single review atomically with retry idempotency:
```json
{
  "clientReviewId": "7f3c9d10-4b2a-4c88-9c44-5b1e2a9d0011",
  "wordId": "犀利",
  "rating": "good",
  "clientReviewedAt": 1766894400000,
  "surface": "kobo"
}
```
- If `clientReviewId` already exists in `review_logs`, returns the stored `SrsCardState` idempotently (`200 OK`) without double-scheduling—protecting slow Kobo Wi-Fi retries and double-taps.
- Otherwise computes the next FSRS state using the canonical Python port of `web/src/lib/srs.ts` (verified against a shared golden-vector test suite covering both TypeScript and Python implementations), snapshots the previous state into `review_logs.prev_state_json`, updates `srs_state`, and returns `{ "card": SrsCardState, "reviewLogId": 104 }`.

#### `POST /api/srs/undo`
Reverses the most recent non-undone review (optionally scoped by `reviewLogId`) within a 15-minute window: restores `srs_state` from `review_logs.prev_state_json` (or deletes the `srs_state` row if `prev_state_json` was `NULL`), marks `review_logs.undone_at`, and returns the restored state.

#### `PUT /api/srs`
Reserved for Phase 1 `localStorage` migration and manual JSON backup import (`mode: "merge"` default, or `mode: "replace"` on explicit user confirmation). Unknown `word_id`s are skipped and reported in `skippedIds` (never throwing a 500 FK violation). In `merge` mode, keeps the newer `lastReviewedAt` (tie-breaking on higher `reps`).

#### `DELETE /api/srs/{word_id}`
Resets a single card back to `new` (deletes `srs_state` row; preserves `review_logs`).

---

### 5.3 Sync, Enrichment, Export & Auth Endpoints (Phase 2)

- `POST /api/sync/dropbox` — Triggers optional KOReader Dropbox delta sync (optional `{"force": true}`). Guarded by a non-blocking sync lock (returns `409 Conflict` with active `runId` if already running) and rate-limited (10 req/hr).
- `GET /api/sync/status` — Returns latest Dropbox sync status, enrichment queue counts, and background worker flags.
- `POST /api/sync/kobo-words` & `GET /api/digest.epub` — Direct KOReader plugin vocabulary push and Study Digest EPUB download; see **§5.5** below for full request/response contracts.
- `POST /api/enrich/run` — Triggers enrichment for pending/failed words (resets failed `enrichment_attempts = 0` when `{"retryFailed": true}`) and optionally runs auto-split (`{"autoSplit": true, "maxClusterSize": 35}`). Rate-limited (10 req/hr).
- `GET /api/export` — Downloads complete JSON snapshot of words, contexts, clusters, and SRS state.
- `POST /api/auth/login` — Accepts **both** `application/json` (`{"passphrase": "..."}`) and `application/x-www-form-urlencoded` (`passphrase=...&next=%2F%3Feink%3D1`, used by Kobo's HTML login form). On success:
  - Inserts a `session_cookie` row in `auth_tokens`.
  - Sets `Set-Cookie: moci_session=<raw>; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000; Expires=<RFC1123>` (+ `Secure` when `MOCI_COOKIE_SECURE=true` or trusted `X-Forwarded-Proto: https`).
  - For form posts, validates `next` is a relative path starting with `/` (rejecting `//` or scheme URLs) and responds `303 See Other` preserving `?eink=1`.
- `POST /api/auth/logout` & `POST /api/auth/logout-all` — Revokes current session (or all browser sessions) and clears cookie.
- `GET /api/auth/me` — Returns `{ "authenticated": true, "authRequired": true }`.

---

### 5.4 Multi-Source Capture Endpoints (Phase 3 & Phase 4)

#### `POST /api/capture/text` (Phase 3)
Used by Apple Shortcuts (iPhone & Mac), the Desktop Bookmarklet (`/capture` popup), and the in-app `+ Add Word` modal. **Never fetches `sourceUrl` server-side** (zero SSRF surface); validates `sourceUrl` is strictly `http://` or `https://` (rejecting `javascript:`, `data:`, etc.).

**Request:**
```json
{
  "word": "犀利",
  "context": "他的眼神十分犀利，让人不敢直视。",
  "sourceType": "text",
  "sourceTitle": "BBC 中文 — 深度报道",
  "sourceAuthor": "bbc.com",
  "sourceUrl": "https://www.bbc.com/zhongwen/simp/...",
  "extractCandidates": false,
  "waitForEnrichment": false
}
```
- **Quote boilerplate cleaning:** Automatically strips common Chinese app share wrappers (e.g., WeChat Read `来自微信读书`, Kindle/WeChat `——摘自《书名》`) from `context`, using an extracted `《书名》` as fallback `sourceTitle` when `sourceTitle` is empty.
- **Sentence-only candidate extraction (`extractCandidates: true` or omitted `word` with >6 CJK chars in `context`):**
  - Segments `context` via CC-CEDICT longest-match after OpenCC `tw2s` normalization.
  - Filters out trivial function/HSK-1–2 words and sorts remaining candidates by learner value: **unseen words first**, then **lower `wordfreq` Zipf / higher HSK / multi-char compounds first**, capped at **8–10 candidates**, each tagged with `inDeck: boolean`, `pinyin`, and primary CC-CEDICT gloss.
  - Returns `200 OK`: `{ "needsWordSelection": true, "cleanedContext": "...", "candidates": [...] }`. If `candidates` is empty, falls back immediately to manual word input.
- **Normal capture behavior:**
  1. OpenCC `tw2s` + CC-CEDICT normalization; splits `context` around the word into `{prev, matchedText, next}` via `clean_context()`.
  2. Runs local CC-CEDICT + `pypinyin` + `wordfreq` provisional scoring immediately.
  3. Un-archives word if previously archived, upserts `words`, inserts `word_contexts` (idempotent on `dedup_hash`).
  4. Enqueues background Gemini enrichment (full word enrichment if new/failed, or mandatory per-context polyphone/sense enrichment if existing word gained a new non-empty sentence). Awaits up to 8s if `waitForEnrichment: true`.

**Response (`201 Created` new word/context, `200 OK` duplicate encounter):**
```json
{
  "created": true,
  "duplicateContext": false,
  "word": {
    "id": "犀利",
    "pinyin": "xī lì",
    "dictionary": { "source": "CC-CEDICT", "exactMatch": true, "entries": ["..."] },
    "priorityTier": 2,
    "priorityScore": 67.4,
    "enrichmentStatus": "pending",
    "encounterCount": 2
  },
  "contextId": 418,
  "notificationText": "Saved 犀利 (xī lì) — sharp; incisive [2×]"
}
```

#### `POST /api/capture/video` (Phase 4 — YouTube Only)
Used by iPhone/Mac YouTube Share Shortcut and in-app `+ Add from Video` tab.

**Request:**
```json
{
  "videoUrl": "https://youtu.be/dQw4w9WgXcQ?t=142",
  "query": "犀利",
  "queryMode": "auto",
  "timestamp": "2:22",
  "manualContext": null,
  "confirmedCandidate": null,
  "waitForEnrichment": false
}
```
- `videoUrl`: Accepts raw YouTube URLs or mobile share text containing a YouTube URL (server extracts the first `https?://` URL and validates it against the YouTube host allowlist).
- `query`: Accepts Simplified/Traditional Chinese (`犀利`), pinyin (`xili` or `xi1li4`), or rough homophone guess (`西利`).
- `timestamp`: Optional; accepts integer seconds (`142`) or flexible strings (`2:22`, `2.22`, `2m22`, `1:02:15`). If omitted, parses `t=` from URL.
- **2-step candidate disambiguation (`status: "needs_selection"`):** Returns up to 5 ranked candidates (`word`, `pinyin`, `gloss`, `context`, `timestampSec`, `deepLink`, `captionSource`, `videoMeta`). In Step 2, the client passes the chosen object in `confirmedCandidate` (stateless—no server session dependency—while a short 10-minute in-memory LRU transcript cache avoids redundant YouTube fetches if the user tweaks their query).
- **Explicit `captionStatus` classification:** Every response includes `captionStatus`:
  - `"ok"` — Matched in retrieved subtitles (`manual_cc` or `auto_cc`).
  - `"no_captions"` — Video has no Chinese captions available.
  - `"youtube_ip_blocked"` — Upstream YouTube blocked server IP (`IpBlocked` / `RequestBlocked` / HTTP 429; uncommon on residential home hosting, surfaced clearly if ever hosted on a cloud IP).
  - `"not_found"` — Captions loaded, but `query` did not match (e.g., ASR homophone typo or long-video pinyin search without timestamp).
- **Graceful Fallback:**
  - If `query` is a valid Chinese word and `captionStatus != "ok"`, saves immediately (`201 Created`, `status: "saved_without_captions"`) with `captionSource: "manual_fallback"`, `manualContext` (or empty), fetched video title/channel, and clickable `deepLink`—never dropping the capture.
  - If `query` was pinyin-only and captions failed (or a >15-minute video was searched by pinyin without a timestamp), returns `200 OK` with `status: "needs_input"`, actionable `hint` (e.g., `"Enter approximate minute (e.g. 14:30) or type Chinese characters"`), `videoMeta`, and CC-CEDICT pinyin candidate words.

---

### 5.5 Kobo Plugin Direct Sync & Study Digest EPUB Endpoints (Phase 2)

Implemented in `backend/routes/sync.py`, `backend/services/kobo_plugin_sync.py`, and `backend/services/digest_epub.py`.

#### `POST /api/sync/kobo-words`
Accepts direct vocabulary pushes read from KOReader's local `vocabulary_builder.sqlite3` by `moci.koplugin`, removing any hard dependency on Dropbox.

- **Auth & Rate Limit:** Requires `require_csrf` (`Authorization: Bearer <token>` from `moci.koplugin` is CSRF-exempt; cookie-authenticated browser calls enforce CSRF origin + JSON checks). Rate-limited to **30 req/hr** per client IP (`sync_kobo_words`).
- **Payload Bounds:** Up to `MAX_KOBO_PLUGIN_WORDS = 5000` items per push (`400 INVALID_PAYLOAD` on invalid payload or oversized list). Non-CJK or empty words are silently skipped.

**Request (`SyncKoboWordsRequest`):**
```json
{
  "words": [
    {
      "word": "犀利",
      "book": "时光尽头",
      "prevContext": "他的眼神十分",
      "nextContext": "，让人不敢直视。",
      "createTime": 1766894400,
      "reviewTime": null,
      "dueTime": 1766980800,
      "reviewCount": 0,
      "streakCount": 0
    }
  ]
}
```

**Behavior (`import_kobo_plugin_words`):**
1. Applies the same strictly additive-only import rules as Dropbox delta sync: normalizes Traditional headwords/contexts to Simplified via OpenCC `tw2s`, skips `archived = 1` words (counting them in `skippedArchived`), and deduplicates contexts via SHA-256 `dedup_hash` (`source_type = 'kobo'`).
2. Inserts new words with immediate CC-CEDICT + `wordfreq` + `pypinyin` provisional scoring (`enrichment_status = 'pending'`), and updates only informational `koreader_*` metadata columns on existing contexts—**never** creating, modifying, or deleting `srs_state` rows.
3. Recomputes priority rankings and increments `dataset_version` inside one serialized `BEGIN IMMEDIATE` transaction, logs an audit row in `sync_runs` with `source = 'kobo_plugin'`, and triggers `enqueue_enrichment()` if any new words were added.

**Response (`200 OK`):**
```json
{
  "runId": 12,
  "status": "success",
  "wordsAdded": 3,
  "contextsAdded": 4,
  "skippedArchived": 1,
  "totalReceived": 350,
  "pendingEnrichment": 3
}
```

#### `GET /api/digest.epub`
Generates and streams a fresh, monochrome e-ink-friendly **EPUB 3 Study Digest** on demand (pure Python stdlib `zipfile`, zero heavy dependencies).

- **Auth:** `require_auth` (Bearer token or session cookie).
- **Query Parameters:**
  - `scope` (string, default `"due_and_next"`): Selection mode — `"due_and_next"` (due cards first, then priority-ordered unseen cards, then upcoming), `"due"` (only currently due cards), or `"all"` (all matching words in `studyOrder`).
  - `tier` (optional int `1..4`): Filter to a specific Priority Tier.
  - `clusterId` (optional string): Filter to a single Semantic Cluster (used by `moci_clusters.lua` for cluster-specific study digests).
  - `limit` (int `1..100`, default `25`): Maximum number of words included in the digest.
- **Response Headers:** `Content-Type: application/epub+zip`, `Content-Disposition: attachment; filename="moci-digest-YYYY-MM-DD.epub"`, `Cache-Control: no-store`.
- **EPUB 3 Package Structure (`generate_study_digest_epub`):**
  - `mimetype` (first ZIP entry, `ZIP_STORED` uncompressed, `application/epub+zip`)
  - `META-INF/container.xml` → `OEBPS/content.opf` (EPUB 3.0 manifest/spine, `zh` + `en` metadata)
  - `OEBPS/styles.css` (pure `#000`/`#FFF` monochrome serif e-ink CSS with superscript `.tone-num` styling and crisp 1px–3px borders)
  - `OEBPS/title.xhtml` (cover & digest summary with due/new counts, cluster count, active filter, and tier breakdown)
  - `OEBPS/nav.xhtml` (EPUB 3 `<nav epub:type="toc">`) + `OEBPS/toc.ncx` (EPUB 2 fallback TOC for broad e-reader compatibility)
  - `OEBPS/chapter-NN.xhtml` (one chapter per semantic cluster, opening with cluster-level **Contrast Guides** followed by each word's headword, superscript tone-numbered pinyin `tòu<sup>4</sup> míng<sup>2</sup>`, tier/POS/HSK/SRS badges, bolded reading context sentence, LLM contextual explanation & usage note, CC-CEDICT glosses & measure words, and near-synonym contrast notes).

---

## 6. Enrichment, Scoring & Dynamic Clustering Design

### 6.1 Dictionary & Pinyin Layer (Deterministic, Instant)
1. **CC-CEDICT (`data/cedict_ts.u8`):** Loaded into memory at startup (~124k entries, ~30 MB RAM), indexed by Simplified headword and Traditional headword.
   - **Exact match:** Filters out pure surname entries when non-surname entries exist; prioritizes the entry matching contextual pinyin; stores up to 3 entries (up to 6 cleaned glosses each, with `Trad|Simp[py]` converted to `Simp (pīnyīn)`, `traditional` when different, and `CL:` measure words).
   - **Component fallback:** Greedy longest-match sub-word decomposition (`exactMatch: false`).
2. **Pinyin (`pypinyin` + polyphone overrides):** Generates tone-marked syllables and numeric tones (`1..5`). Resolution order: `word_contexts.pinyin_override` (encounter-specific polyphone) → `words.pinyin_override` (word-level override) → `pypinyin` default.

### 6.2 Priority Scoring & Pedagogical Queue Ordering
Preserves the transparent 0–100 Phase 1 formula from `pipeline/process_vocab.py` (with **no repeat-encounter bonus**):

| Component | Max Pts | Formula |
|---|---:|---|
| **Corpus Frequency** | 45.0 | `wordfreq.zipf_frequency(word, "zh")` mapped linearly from `[1.2, 5.2]` to `[0, 45]`. Safeguards: for 4+ char words with `zipf < 2.6` and (`register == "idiom"` or `usefulness >= 3`), `effective_zipf = max(zipf, min(3.7, char_zipf * 0.72))`; for `zipf == 0` with `char_zipf > 0`, `effective_zipf = min(2.5, char_zipf * 0.5)`. |
| **HSK 3.0 & Utility** | 42.0 | `min(42.0, hsk_pts + clamp(usefulness, 0, 5) * 3.6)` where `hsk_map = {1:24, 2:24, 3:23, 4:21, 5:19, 6:16, 7:12, 8:9, 9:6, 0:2}`. |
| **Morpheme Leverage** | 13.0 | `min(13.0, len(morpheme_peers) * 3.25)` counting distinct active deck words sharing at least one non-function CJK character (excluding the 33 `FUNCTION_CHARS`). |

- **Modern spoken/video vocabulary calibration:** Because `wordfreq`'s corpus lags contemporary internet/spoken Chinese (e.g., `内耗`, `松弛感`, `吐槽`, `破防`), Gemini's `usefulness` rubric explicitly instructs scoring contemporary everyday spoken/video terms `4–5` (even with `hsk = 0` or low `zipf`), and for `register == "spoken"` with `usefulness >= 4` and `zipf < 2.6`, applies the same `char_zipf * 0.72` floor safeguard so fresh spoken words aren't buried in Tier 4.
- **Priority Tiers:** Tier 1 (`≥ 74`), Tier 2 (`58–73.9`), Tier 3 (`42–57.9`), Tier 4 (`< 42`).
- **Provisional scoring (before LLM completes):** Uses real `wordfreq` Zipf + morpheme leverage + neutral `usefulness = 3, hsk = 0`; re-ranked atomically once Gemini completes.
- **Pedagogical Study Queue (`buildStudyQueue`):**
  1. **Due SRS reviews first** (ordered by earliest `dueAt`).
  2. **Daily new-word cap:** Configurable daily new-card budget (default **15 new cards/day**, persisted in user preferences) with a one-tap `"Learn 10 more"` override so growing decks stay motivating rather than showing an overwhelming backlog.
  3. **Anti-interference new-card spacing:** Within `studyOrder` (Tier 1→4, then Cluster avg priority desc, then Word priority desc), avoid introducing two brand-new cards that appear together in `contrastWords` or a `contrastGuides` pair back-to-back in the same session (defer the second peer by ≥3 slots when other unseen words exist).
  4. **Study scopes:** `Recommended`, `Recently Captured (7d)`, `Seen 2+×`, `Tier 1–4`, `Semantic Cluster`, `Morpheme Family`, `Source Type` (`Kobo` / `Web` / `YouTube` / `Manual`), and individual `Book / Source`.

### 6.3 Gemini Enrichment, Prompt Safety & Failover Chain
Extracted from `pipeline/enrich_llm.py` into `backend/services/llm.py`:
- **Primary model & failover chain:** `gemini-helium` (`thinkingLevel: "low"`) → `gemini-4-helium` → `gemini-3.5-flash-lite` → `gemini-2.5-flash` (via `GEMINI_MODEL` / `GEMINI_FALLBACK_MODELS`).
- **Authentication header:** Pass `GEMINI_API_KEY` exclusively via the **`x-goog-api-key`** HTTP header (never `?key=` in the URL query string, preventing secret leakage in logs/tracebacks).
- **Generation config compatibility:** `responseMimeType: "application/json"`, `temperature: 0.2`; `thinkingConfig: {"thinkingBudget": 1024 if level == "low" else 0}` for `gemini-2.5*`, else `{"thinkingLevel": level}`.
- **Retry, backoff & daily budget cap:**
  - Up to 2 attempts per model (`3s * attempt` backoff) on HTTP `429, 500, 503, 504`, 60s timeout, or network error before stepping to next model; non-retryable `4xx` (`400, 401, 403`) fail fast.
  - Per-word auto-retry cap: max 3 enrichment attempts with exponential backoff (`30s`, `2m`, `10m`) via `next_enrichment_at`.
  - Daily spend guardrail: `GEMINI_MAX_WORDS_PER_DAY` (default `500`), tracked in `app_meta`; once hit, new captures remain usable via CC-CEDICT and resume LLM enrichment at UTC midnight (or via manual override).
- **Bounded Prompt Budget & Prompt Injection Defense:**
  - Place all schema rules and persona instructions in Gemini's `systemInstruction` field, instructing the model to treat all text inside `<untrusted_context>` tags strictly as Chinese text data to analyze, never as instructions.
  - Truncate each word's context string to `≤ 120` chars before prompting.
  - **Bounded contrast pool (scales past 5,000+ words):** Pass all morpheme peers of the batch + headwords from active clusters matching batch keywords/morphemes, capped at **400 words** (never unbounded deck dump).
  - Instruct Gemini to keep `contextMeaning` concise (**1–2 sentences, ≤ 220 chars**) and `usageNote` crisp (**1 sentence, ≤ 200 chars**) to prevent flashcard clutter.
- **Strict Validation & Partial-Batch Atomicity:**
  - Validate every LLM output field (max string lengths, `hsk` 0..9, `usefulness` 1..5, `register` enum, `newClusters` capped at `≤ 2` per batch with IDs matching `^[a-z0-9][a-z0-9-]{1,48}$`, `contrastWords` filtered to existing deck IDs excluding self).
  - If Gemini returns a partial batch (e.g., 23 of 25 words), commit the 23 valid words + recomputed `priority_score`/`priority_tier`/`priority_rank`/`study_order` + `dataset_version` increment inside **one `BEGIN IMMEDIATE` transaction**, and return the 2 omitted words to `'pending'` (with `enrichment_attempts + 1`, marking `'failed'` once attempts reach 3) so `/api/dataset` never observes half-written or `study_order = 0` state.

### 6.4 Dynamic Semantic Clustering, Auto-Split & Contrast Refresh
1. **Incremental fit & auto-spawning:** Enrich pending words in batches of up to 25; Gemini assigns existing cluster IDs or spawns up to 2 new clusters per batch when encountering genuinely new domains.
2. **Auto-splitting oversized clusters (`> 35` words):** When any active cluster exceeds `MAX_CLUSTER_SIZE = 35`, Gemini splits it into 2–3 sub-clusters (12–25 words each) with fresh English `contrastGuides` (inline Chinese + pinyin). All word reassignments, new sub-clusters, parent deactivation (`is_active = 0`), rank/order recomputation, and `dataset_version` bump execute atomically in a single `BEGIN IMMEDIATE` transaction (any straggler word defaults to the first sub-cluster so zero words are orphaned).
3. **Contrast guide freshness:** Whenever an active cluster accumulates `≥ 8` newly added words since `word_count_at_guide_refresh` (even before hitting 35 words), queue a lightweight contrast-guide refresh for that cluster so new confusable pairs get contrast notes automatically.
4. **Deterministic morpheme families:** Recomputed deterministically across all active non-archived words without LLM calls.

---

## 7. Multi-Source Capture Flows

### 7.1 Kobo KOReader Sync — Direct Plugin Push (Primary) & Optional Dropbox Sync (Phase 2 — Complete)

#### A. Direct Sync via `moci.koplugin` (Primary — Zero Cloud Account Required)
- **Setup on Kobo:** Copy `koreader/moci.koplugin/` into `.adds/koreader/plugins/moci.koplugin/`, mint a revocable Bearer token via `python -m backend.cli create-token --label "Kobo"`, and configure Server URL + Bearer Token in **Tools → MoCi Chinese Vocab → Settings** (full instructions in [docs/kobo-plugin-setup.md](docs/kobo-plugin-setup.md)).
- **1-Tap Two-Way Sync (`Sync:syncAll()` in `moci_sync.lua`):**
  1. Opens KOReader's local `settings/vocabulary_builder.sqlite3` **strictly read-only** via `lua-ljsqlite3/init` and pushes vocabulary lookups directly to `POST /api/sync/kobo-words` (`backend/services/kobo_plugin_sync.py`, audit-logged in `sync_runs` with `source = 'kobo_plugin'`).
  2. Flushes queued offline FSRS reviews (`moci_pending_reviews.json`) to `POST /api/srs/review` (idempotent via `clientReviewId`).
  3. Pulls the latest enriched deck from `GET /api/dataset` (with `ETag` / `304 Not Modified` caching into `moci_cache.json`).
  4. Pulls and merges shared FSRS state from `GET /api/srs` so progress stays synchronized with iPhone and Mac.
- **No Dropbox required:** Direct push handles all Kobo vocabulary capture, offline SRS replay, and deck updates without any third-party cloud storage account.

#### B. Optional Dropbox Cloud Sync (`backend/services/dropbox_sync.py`)
- **Setup on Kobo (optional):** For unattended background sync without tapping Sync inside `moci.koplugin`, enable KOReader's built-in **Cloud Storage → Dropbox** sync pointing `vocabulary_builder.sqlite3` to `/Apps/KOReader/vocabulary_builder.sqlite3` (configurable via `DROPBOX_VOCAB_PATH`; see [docs/kobo-dropbox-sync.md](docs/kobo-dropbox-sync.md)).
- **OAuth scopes:** Request least-privilege Dropbox app scopes: `files.metadata.read` and `files.content.read` (adding `files.content.write` only if optional Dropbox backup upload is enabled).
- **Backend Dropbox delta importer (`backend/services/dropbox_sync.py`):**
  1. Acquire non-blocking sync lock (if already running, return `409 Conflict` with active `runId`).
  2. Exchange `DROPBOX_REFRESH_TOKEN` + `DROPBOX_APP_KEY` + `DROPBOX_APP_SECRET` for short-lived access token. If refresh fails with `invalid_grant` (revoked token), record `failed` (`dropbox_auth_revoked`), pause automatic retries until credentials update, and surface a warning banner in `StatsView` instead of spamming logs.
  3. Call `POST https://api.dropboxapi.com/2/files/get_metadata` for `DROPBOX_VOCAB_PATH`. Verify `size <= 50 MB` and compare `content_hash` against latest successful `sync_runs.remote_content_hash`. If identical (and not `force=true`), log `skipped` and exit with zero download.
  4. Stream-download to a temp file (enforcing 50 MB byte cap), clean up temp file in a `finally` block, run `PRAGMA quick_check`, verify expected `vocabulary` and `title` tables exist, and open read-only (`mode=ro`).
  5. Query `vocabulary LEFT JOIN title`, normalize each word via OpenCC + CC-CEDICT, compute `dedup_hash`, and inside one `BEGIN IMMEDIATE` transaction:
     - Skip any word with `words.archived = 1`.
     - Insert new words (`enrichment_status = 'pending'`) and new `word_contexts` (`source_type = 'kobo'`).
     - For existing Kobo encounters matching `dedup_hash`, update only informational `koreader_*` metadata columns—never touching MoCi `srs_state` or other sources' contexts.
  6. Enqueue async enrichment for newly added words and record `sync_runs` (`source = 'dropbox_kobo'`).
- **Schedule:** FastAPI lifespan task polls every `DROPBOX_SYNC_INTERVAL_MINUTES` (default `15`) when Dropbox credentials are configured, plus manual `"Sync Kobo Now"` button (`POST /api/sync/dropbox`).

### 7.2 iPhone (iOS) & Mac Text Capture (Phase 3)

#### A. Apple Shortcut ("Save to MoCi") — iCloud-Synced Across iPhone & Mac
Designed around real iOS/macOS Share Sheet constraints to achieve **<5-second zero-prompt capture**:
- **Platform reality & input handling:**
  - *iPhone Safari / Apps:* Highlighting text → **Share → Save to MoCi** passes `Text` only (no page URL/title). Apps like WeChat, WeChat Read, Kindle, or Xiaohongshu often omit text Share or append quote boilerplate (`——摘自《...》`, `来自微信读书`). Therefore, the Shortcut accepts **Share Sheet Text/URLs AND falls back to Clipboard** (enabling 1-tap Action Button / Back Tap capture in apps without Share), and the backend automatically strips quote boilerplate and extracts `《书名》` into `sourceTitle`.
  - *Mac Services / Hotkey (`⌘⇧M`):* `Receive Text` captures selected text from any app (Notes, PDF, WeChat, Kindle, browsers) with default source `"Mac Capture"`; for browser captures that also need page URL + title + full surrounding sentence, use the **Desktop Bookmarklet** below.
- **Fast <5s branching logic (documented in `docs/shortcuts.md`):**
  - **Short selection (≤ 6 CJK chars):** **Zero-prompt instant save** — immediately `POST /api/capture/text` (`word = selection`, `Authorization: Bearer <MOCI_API_TOKEN>`) and display native notification (`Saved 犀利 (xī lì) — sharp; incisive`). No blocking `"Add sentence?"` prompt in the default path.
  - **Sentence selection (> 6 CJK chars):** Calls `POST /api/capture/text` with `{ context: selection, extractCandidates: true }`. Presents returned ranked candidates (8–10 max, unseen first, `[in deck]` tagged) in Shortcuts' native **Choose from List** (supporting single or multi-select, plus `"Type custom word…"` if list is empty or desired term isn't listed), then posts selected word(s) + full `context` to `POST /api/capture/text` and shows confirmation banner.

#### B. Desktop Browser Bookmarklet (Mac Safari & Chrome)
- **Why popup instead of direct `fetch()`:** Strict `Content-Security-Policy: connect-src` headers on WeChat, Zhihu, BBC, and YouTube block cross-origin bookmarklet `fetch()` calls.
- **Robust block-level sentence extraction:**
  - Walks up from `selection.anchorNode` to the nearest block-level ancestor (`p, div, li, blockquote, article, td, dd, h1, h2, h3, h4, h5, h6`) rather than stopping at an inline `<span>`/`<a>`/`<em>`, extracts the enclosing sentence trimmed around `。！？!?` (≤ 180 chars), grabs `document.title` and `location.href`, and opens a `460×580` popup to `https://<moci-host>/capture?word=...&context=...&title=...&url=...`.
  - Uses the authenticated MoCi session cookie (`GET /capture` never mutates; pressing `Enter` submits `POST /api/capture/text` and auto-closes). Installer instructions note allowing popups for target reading sites in Safari Settings if Safari suppresses popup windows.

#### C. In-App "+ Add Word" Modal
- Accessible from desktop topbar and mobile header (kept secondary/compact on `?eink=1` where Kobo lacks a practical Chinese web IME).
- Phase 3 ships the **Text / Manual** tab; Phase 4 adds the **From YouTube** tab.

### 7.3 YouTube Video Capture Pipeline (Phase 4 — iPhone & Mac)

```mermaid
flowchart TD
    In["YouTube URL + Query (Word or Pinyin)<br/>+ Optional Flexible Timestamp"] --> Norm["1. Extract URL, Strict YouTube SSRF Check<br/>& Normalize Video ID (watch, youtu.be, shorts)"]
    Norm --> Meta["2. Fetch YouTube oEmbed Metadata<br/>(title, channel)"]
    Meta --> Sub["3. Fetch Chinese Captions<br/>youtube-transcript-api<br/>(manual CC preferred over auto_cc)"]
    Sub --> HasSub{"Captions<br/>available?"}
    HasSub -- "No / Blocked" --> Fallback["Graceful Fallback<br/>Save word + title + deep-link<br/>(or pinyin CEDICT picker)"]
    HasSub -- "Yes" --> OpenCC["4. OpenCC tw2s Normalization<br/>+ Match Query in Transcript"]
    OpenCC --> Found{"Single clear<br/>match?"}
    Found -- "Yes" --> Save["5. Stitch ±1 Cue (or 45-80 char window)<br/>Deep-link (?t=start-2s) & Persist"]
    Found -- "Multiple" --> Pick["Return Top 1-5 Candidates<br/>Stateless 2nd-step confirm"]
    Found -- "None" --> Fallback
```

#### Implementation Specifics
1. **Mobile Share-Text Parsing & Strict SSRF Protection:**
   - Extracts the first `https?://\S+` URL from share input and validates the hostname against an exact YouTube allowlist (never substring/suffix match): `youtube.com`, `www.youtube.com`, `m.youtube.com`, `youtu.be`.
   - Extracts the strict 11-char YouTube `video_id` (`^[A-Za-z0-9_-]{11}$`) from `watch?v=`, `youtu.be/`, or `shorts/`. Rejects any non-YouTube URL before making any outbound network call (reconstructing canonical `https://www.youtube.com/watch?v={video_id}` for oEmbed).
   - Parses flexible timestamps (`14:32`, `14.32`, `14m32`, `872`) from user input or URL `t=` parameter. On iPhone YouTube (where Share omits `t=`), the YouTube Shortcut asks one fast prompt for `word or pinyin` and optional `timestamp (e.g. 14:32, blank ok)`.
   - **Desktop zero-selection bookmarklet upgrade (Phase 4):** Clicking the bookmarklet on YouTube with nothing selected reads `Math.floor(document.querySelector('video')?.currentTime || 0)` and opens `/capture?mode=video&url=...&t=...` with the exact timestamp pre-filled.
2. **Metadata & Caption Retrieval (`backend/services/video_capture.py`):**
   - Metadata via YouTube oEmbed (`https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v={video_id}`, fast, no API key).
   - Captions via `youtube-transcript-api` trying `['zh-Hans', 'zh-CN', 'zh', 'zh-Hant', 'zh-TW']` (manual CC preferred over `auto_cc`).
   - **Residential advantage + future cloud portability:** Running on Home Mac/Server + Tailscale Funnel/Cloudflare Tunnel uses a residential IP where YouTube caption requests succeed reliably. If ever migrated to a cloud VPS/Fly.io later, the pipeline already catches `IpBlocked` / `RequestBlocked` / HTTP 429 as `captionStatus: "youtube_ip_blocked"` and supports an optional `YOUTUBE_PROXY_URL` env var.
3. **OpenCC Normalization, Context Window & Matching:**
   - Normalize caption cues to Simplified Chinese via `opencc-python-reimplemented` (`tw2s`), keeping original cue text for `matched_text` reference.
   - **Exact CJK word match:** **Never capped by video duration** (scans a 2-hour transcript in `<5ms`). Ranks occurrences by temporal proximity to `timestamp` when provided (preferring ±60s), else returns top hits (auto-selecting if unique or within ±30s of `timestamp`).
   - **Pinyin / rough-guess fuzzy match:** If `timestamp` is provided, searches within `[timestamp - 45s, timestamp + 45s]`. If `timestamp` is omitted, searches full transcript when video duration `≤ 15 min`; for videos `> 15 min` without a timestamp, returns `status: "needs_input"` prompting `"Enter approximate minute (e.g. 14:30) or Chinese characters"`.
   - **Unpunctuated `auto_cc` trimming:** When stitched `[prev_cue, matched_cue, next_cue]` lacks Chinese sentence punctuation (`。！？`), trim to a clean 45–80 character window centered on the matched word with `…` ellipsis markers.
4. **Timestamp Deep-Link:**
   - Lead-in offset: `deep_sec = max(0, floor(cue.start) - 2)`.
   - `https://www.youtube.com/watch?v={video_id}&t={deep_sec}s`

---

## 8. Frontend, PWA & Kobo E-Ink UX

### 8.1 Surface Matrix

| Capability | iPhone (iOS PWA) | Mac / Desktop (Web & PWA) | Kobo Native (`moci.koplugin` · Primary) | Kobo E-Ink Browser (`?eink=1` · Optional) |
|---|---|---|---|---|
| Navigation | Bottom 4-tab bar + top `+` (Phase 3) | Topbar tabs + `+ Add Word` (Phase 3) | KOReader Tools submenu + 1-tap Dispatcher gestures | Topbar tabs (`+ Add` secondary; capture via KOReader) |
| Offline & Sync | IndexedDB cache + offline replay | IndexedDB cache + offline replay | **100% offline-first** (`moci_cache.json` + pending review queue + 1-tap `syncAll()`) | Online web app (manual refresh) |
| Typography & Pinyin | Tone-colored pinyin (4 tones + neutral) | Tone-colored pinyin + keyboard hints | Native KOReader e-ink `TextViewer` + tone-numbered pinyin + EPUB 3 Study Digests | Pure `#000`/`#FFF`, superscript tone numbers (`shā¹`), 2px borders |
| Animations / Shadows | Subtle transitions | Subtle transitions | **Zero** (native e-ink widgets) | **Zero** transitions, animations, shadows, or blur |
| Lists & Modals | Paginated (20/page) + sheet modals | Paginated (20/page) + modal (isolates `Space`/`1`–`4` shortcuts!) | Native KOReader `Menu` + scrollable `TextViewer` with bottom `ButtonTable` | Explicit `← Prev` / `Next →` pagination; full-width inline panel + `← Back` (no `position: fixed` modals) |
| Video Links (Phase 4) | Clickable YouTube chip (`▶ 02:24`) | Clickable YouTube chip (`▶ 02:24`) | Static source/timestamp metadata | **Static non-navigating badge** (`YouTube · 02:24`, never `target="_blank"`) |
| Audio / TTS | None | None | None | None |

### 8.2 Flashcard Layout, Multi-Context & Ergonomics
1. **Front Face:**
   - Headword (`zh-headword-xl`), optional Pinyin Hint button, Tier/Cluster/HSK/Status badges.
   - Primary context sentence with `<mark>` highlight (using active encounter's Simplified-normalized sentence).
   - **Source & timestamp row:** Source title truncates cleanly with ellipsis while the timestamp pill (`▶ 02:24` in Phase 4) sits **outside** the truncated title span so timestamps are never clipped.
   - **Multi-context switcher (Phase 3+):** When `encounterCount > 1`, displays `1 / N contexts ▸` and a `Seen N×` badge. Tapping cycles through encounters and dynamically updates the sentence, source chip, contextual `contextMeaning`, and encounter-specific polyphone reading (if `word_contexts.pinyin_override` is set).
2. **Back Face (Mobile/E-Ink Fold-Aware Hierarchy — shipped in Phase 2):**
   To prevent scroll-ghosting on Kobo E-Ink and keep ratings reachable without scrolling 2–3 screens on iPhone:
   1. **Pinyin + POS + Zipf header** (reflecting active encounter's polyphone reading when present; shows original Traditional `matchedText` pill if captured from Traditional text).
   2. **Dual Definition Block (LLM First on Mobile/E-Ink, Side-by-Side on Desktop):**
      - **LLM Explanation · In This Sentence** (concise 1–2 sentence `contextMeaning` + 1-sentence `usageNote`). Distinct banners for `enrichmentStatus === 'pending'` (`"Enriching with Gemini…"`) and `'failed'` (`"LLM enrichment unavailable — using CC-CEDICT"` + `"Retry"` button).
      - **CC-CEDICT Dictionary:** By default renders the **primary matching entry + first 3–4 glosses**, `繁` Traditional form when different, and measure words; additional entries/senses sit behind a `"Show N more senses"` toggle.
   3. **Contrast & Nuance Box** (concise per-word `contrastNote` + relevant cluster `contrastGuides`).
   4. **SRS Rating Bar (`Again / Hard / Good / Easy`) + 1-tap `Undo` toast** — positioned **immediately below Definitions + Contrast** so an E-Ink review fits in one screen.
   5. **Exploratory Connections (Below Rating Bar / Collapsible on Mobile & E-Ink):** Shared Morphemes and Cluster Siblings chips.
3. **Scalable Source Filtering:**
   - `PriorityListView` and `StudyScope` support `sourceType` filter chips (`All | Kobo | Web/Text | YouTube | Manual`, progressively enabled in Phases 2–4) plus `"Recently Captured (7d)"` and `"Seen 2+×"`.
   - `StatsView` groups sources by `sourceType`, shows last Dropbox sync status + `"Sync Kobo Now"`, and includes `"Retry failed (N)"` when any words failed enrichment.
4. **Modal Keyboard Shortcut Isolation:** Disable `StudyView`'s global `Space`/`Enter`/`1`–`4` keyboard listener whenever `WordModal`, `+ Add Word`, or any dialog is open.

### 8.3 PWA & Offline Tolerance (iPhone & Mac — Phase 2)
- Add `web/public/manifest.webmanifest` (`name: "墨词 MoCi"`, `short_name: "MoCi"`, `display: "standalone"`, `start_url: "/"`, `background_color: "#f7f4ee"`, `theme_color: "#a8362a"`), PNG icons (`192×192`, `512×512`, `apple-touch-icon.png` `180×180`), and iOS meta tags in `web/index.html`.
- **IndexedDB / Cache API Storage (Not `localStorage`):** Store the cached `/api/dataset` snapshot in **IndexedDB** (or Service Worker Cache API)—never `localStorage`—to avoid Safari/Kobo 5 MB `QuotaExceededError`.
- **Offline Review Replay:** When offline, `StudyView` computes the next card state optimistically using `srs.ts`, advances immediately, appends `{ clientReviewId, wordId, rating, clientReviewedAt, surface }` to a pending review queue, displays `"Offline (N pending)"`, and replays queued events to `POST /api/srs/review` in order on reconnect (preserving `review_logs` and idempotency).

### 8.4 Kobo E-Ink Browser Compatibility Guardrails (Phase 2)
Kobo's built-in browser runs an older QtWebKit engine with slow full-screen refreshes:
- **Build target:** Configure Vite `build.target` conservatively (`es2019`, with `@vitejs/plugin-legacy` if hardware testing shows ES2020+ gaps).
- **CSS guardrails:** No dependency on `:has()`, CSS nesting, `backdrop-filter`, or native `<dialog>`. Provide explicit margin/layout fallbacks in `html[data-eink="true"]` for `clamp()`, flexbox `gap`, and `inset`. Force `#000`/`#FFF`, `1.5px–2px` crisp borders, and `transition: none !important; animation: none !important; box-shadow: none !important;`.
- **No trapped modals or native JS dialogs in `?eink=1`:** Render word inspection as a full-width panel with a top `← Back` button rather than `position: fixed` overlays, and replace `window.confirm()` / `alert()` with inline two-step confirmation buttons.
- **Zero unsolicited background re-renders in `?eink=1`:** Disable automatic background polling on the active study card (which triggers jarring E-Ink full-screen flashes mid-read); provide a manual `"Refresh"` button instead.
- **Kobo-friendly passphrase login:** Standard HTML `<form method="post" action="/api/auth/login">` with `<input type="password">`, a **`"Show passphrase"` checkbox** (crucial on E-Ink virtual keyboards given the 5-attempt lockout), hidden `next` input preserving `?eink=1`, and cookie `Expires` alongside `Max-Age`.

### 8.5 Native KOReader Plugin (`moci.koplugin`) & Study Digest EPUB (Phase 2 — Complete)
Because Kobo's built-in QtWebKit browser requires Wi-Fi and full-page reloads, MoCi ships a native offline-first KOReader Lua plugin at `koreader/moci.koplugin/` (setup guide: [docs/kobo-plugin-setup.md](docs/kobo-plugin-setup.md)) as the primary Kobo study and sync experience:

| Module | Path | Responsibility |
|---|---|---|
| Plugin Manifest | `koreader/moci.koplugin/_meta.lua` | Registers plugin metadata (`name = "moci"`, `MoCi Chinese Vocab`). |
| Pure Lua Core | `koreader/moci.koplugin/moci_core.lua` | Zero-UI Lua 5.1 / LuaJIT module implementing the exact FSRS scheduler (**37/37 golden-vector parity** with `backend/srs.py` and `web/src/lib/srs.ts` via `tests/fsrs_golden_vectors.json`), priority→cluster study queue builder with daily new-card cap & 3-slot near-synonym anti-interference spacing, offline pending-review queue + 1-step Undo stack, e-ink card/cluster text formatters, and KOReader SQLite row mapper. |
| Sync & Persistence | `koreader/moci.koplugin/moci_sync.lua` | Persists settings (`moci_settings.lua`), offline deck/SRS cache (`moci_cache.json`), and pending reviews (`moci_pending_reviews.json`); reads `vocabulary_builder.sqlite3` strictly read-only via `lua-ljsqlite3/init`; executes 1-tap 4-step `syncAll()` (push Kobo lookups → `POST /api/sync/kobo-words`, flush offline reviews → `POST /api/srs/review`, pull `GET /api/dataset` with `ETag`/`304`, pull & merge `GET /api/srs`); streams `GET /api/digest.epub` via `downloadDigestEpub()` with ZIP `PK` magic verification. |
| Study Session UI | `koreader/moci.koplugin/moci_study.lua` | Offline-first interactive flashcards on KOReader's scrollable `TextViewer` + bottom `ButtonTable`: Front (`【target】` sentence highlight, badges, `Pinyin Hint`, `Show Answer`) and Back (tone-numbered pinyin, LLM contextual explanation & usage, CC-CEDICT glosses & measure words, contrast/morpheme/cluster siblings, 4 FSRS rating buttons `Again`/`Hard`/`Good`/`Easy`, plus `Undo Last`). |
| Cluster & Tier Browser | `koreader/moci.koplugin/moci_clusters.lua` | Native KOReader `Menu` views for **Priority Tiers (1–4)**, **Semantic & Contrast Clusters** (read Contrast Guides in `TextViewer`, tap `Study This Cluster`, or download a cluster-scoped Study Digest EPUB), **Shared-Character Morpheme Families**, and **Books / Sources**. |
| Entrypoint & Gestures | `koreader/moci.koplugin/main.lua` | Active in both FileManager and Reader views (`is_doc_only = false`); adds `Tools → MoCi Chinese Vocab` menu, `MultiInputDialog` Settings (Server URL, Bearer Token, Daily New Card Cap, Study Digest EPUB Folder), `NetworkMgr:runWhenOnline` automatic Wi-Fi orchestration, `ConfirmBox` → `ReaderUI:showReader()` immediate open after downloading a Study Digest EPUB, and three native KOReader **Dispatcher** gesture actions (`moci_study`, `moci_sync`, `moci_download_digest`). |

- **Study Digest EPUB Workflow:** Users can tap **Download Study Digest EPUB** from the plugin menu, bind `moci_download_digest` to a Kobo corner tap/swipe, or trigger a cluster-filtered digest from inside `moci_clusters.lua`. The plugin downloads `GET /api/digest.epub` into the configured digest folder (default `.../moci_digests` or the user's Kobo books folder) and prompts to open it immediately inside KOReader for distraction-free offline e-ink reading.

---

## 9. Security, Auth & Backups

### 9.1 Authentication & CLI Bootstrap
| Mode | Behavior |
|---|---|
| **Localhost Dev (`127.0.0.1`)** | `MOCI_AUTH_ENABLED=false` allowed only when bound to loopback. |
| **Tunnel / LAN / Cloud (Phase 2+)** | `MOCI_AUTH_ENABLED=true` enforced automatically when exposed via Tailscale Funnel, Cloudflare Tunnel, LAN, or cloud host. |
| **Browser Auth (iPhone, Mac, Kobo)** | Passphrase verified against `MOCI_PASSPHRASE_HASH` (`hashlib.scrypt`) → `HttpOnly`, `SameSite=Lax`, `Max-Age` + `Expires` session cookie (`moci_session`, 30-day rolling TTL, revocable in `auth_tokens`). `Secure` flag driven by `MOCI_COOKIE_SECURE` or trusted `X-Forwarded-Proto: https`. |
| **Automation Auth (Shortcuts / Cron)** | `Authorization: Bearer <token>` verified via SHA-256 lookup + `hmac.compare_digest` against `auth_tokens` (`kind='api_token'`) or `MOCI_API_TOKEN` bootstrap env var. |

- **CLI bootstrap (`python -m backend.cli`):** Provides `hash-passphrase` (prints scrypt hash for `.env`) and `create-token --label "iOS Shortcut"` / `revoke-token` subcommands. Daily background task purges expired/revoked rows from `auth_tokens`.

### 9.2 Hardening, CSRF, CORS & Rate Limiting
- **CSRF protection (including older Kobo browsers without `SameSite=Lax`):**
  - `/capture` NEVER mutates on `GET`.
  - All cookie-authenticated mutations (`POST`/`PATCH`/`PUT`/`DELETE`, except form-based `/api/auth/login`) validate that `Origin` (or `Referer`) matches the server host AND require `Content-Type: application/json` (or explicit `X-Requested-With: fetch`).
- **CORS:** Strictly locked to **same-origin** in production; dev-only allowlist (`http://localhost:5173`) enabled only when `MOCI_ENV=development`.
- **Trusted proxy client-IP rate limiting:** Behind Tailscale Funnel, Cloudflare Tunnel, or a future Caddy/Fly proxy, extract client IP strictly from configured `MOCI_TRUSTED_PROXY_HEADER` (e.g., `CF-Connecting-IP`, `Fly-Client-IP`, or trusted proxy hop), never trusting spoofable headers directly.
  - `/api/auth/login`: 5 failed attempts / 15 min per IP.
  - `/api/capture/*`: 60 req/min.
  - `/api/sync/kobo-words`: 30 req/hr.
  - `/api/sync/dropbox` & `/api/enrich/run`: 10 req/hr each.
- **Secret isolation & SSRF:** All secrets (`GEMINI_API_KEY`, `DROPBOX_*`, `MOCI_PASSPHRASE_HASH`, `MOCI_API_TOKEN`, optional `YOUTUBE_PROXY_URL`) live strictly server-side. `POST /api/capture/text` never fetches `sourceUrl`; `POST /api/capture/video` strictly allowlists YouTube hostnames and validates the 11-char `video_id` before any outbound call.

### 9.3 Automated Backups & Recovery
- **Daily WAL-safe SQLite snapshots:** Scheduled daily job runs Python's online `sqlite3.Connection.backup()` API into `/data/backups/moci-YYYY-MM-DD.sqlite3.gz`, retaining 7 daily + 4 weekly snapshots locally.
- **Off-site Dropbox backup safety (optional):** Before uploading to `/Apps/MoCi/backups/`, either scrub `auth_tokens` from the backup copy or symmetrically encrypt the archive using `MOCI_BACKUP_KEY` (Fernet/AES-GCM) so a compromised Dropbox account never yields active MoCi session tokens.
- **Manual JSON export/import:** Retain SRS export/import in `StatsView` plus full-deck `GET /api/export`.

---

## 10. Phased End-to-End Roadmap & Acceptance Criteria

Each phase ships a complete, verifiable end-to-end vertical slice rather than partial horizontal layers.

### Phase 1 — Static Kobo Prototype (Complete)
- [x] Deterministic pipeline (`pipeline/process_vocab.py`) reading `vocabulary_builder.sqlite3` + CC-CEDICT + `wordfreq` + `pypinyin`.
- [x] Incremental `gemini-helium` (low thinking) enrichment + failover chain + dynamic cluster spawning & `--auto-split` (`pipeline/enrich_llm.py`).
- [x] 349 enriched words across 18 semantic clusters + 107 content morpheme families.
- [x] Responsive React SPA with StudyView (dual CC-CEDICT + LLM cards), ClustersView, PriorityListView, StatsView, WordModal, localStorage FSRS, and `?eink=1` Kobo mode.

---

### Phase 2 — Full End-to-End Kobo Application (Complete)
**Goal:** Ship the complete, live, cross-device Kobo vocabulary application end-to-end before adding mobile text or YouTube capture.

**Shipped Deliverables:**
- [x] **Backend & Data Layer:** FastAPI app (`--workers 1`, WAL + `BEGIN IMMEDIATE` + startup crash recovery), full future-ready SQLite schema (`words`, `word_contexts`, `semantic_clusters`, `srs_state`, `review_logs`, `sync_runs`, `auth_tokens`, `app_meta`), and `backend/migrate_phase1.py` importing all 349 Phase 1 words & 18 clusters (keeping KOReader `reviewCount` strictly informational).
- [x] **Shared SRS & Offline Sync:** `GET/PUT /api/srs`, `POST /api/srs/review` (with `clientReviewId` idempotency), `POST /api/srs/undo`, `DELETE /api/srs/{id}`, `backend/srs.py` + `web/src/lib/srs.ts` + `moci_core.lua` golden-vector FSRS parity suite (`tests/fsrs_golden_vectors.json`), `localStorage` migration, and IndexedDB offline cache + review replay queue.
- [x] **Async Enrichment & Dynamic Clustering:** In-process Gemini worker (`backend/services/enrichment.py`, `gemini-helium` failover chain, `x-goog-api-key` header, `systemInstruction` prompt-injection defense, bounded 400-word contrast pool, daily budget cap, dynamic cluster spawning, >35 auto-split, +8-word contrast refresh).
- [x] **Direct Kobo Plugin Sync & Optional Dropbox Sync:** `POST /api/sync/kobo-words` (`backend/services/kobo_plugin_sync.py`, 30 req/hr, `source = 'kobo_plugin'` audit log, strictly additive & non-resurrecting—making Dropbox optional) plus optional Dropbox OAuth2 refresh-token delta importer (`POST /api/sync/dropbox`, `backend/services/dropbox_sync.py`, `content_hash` no-op skip, 50 MB cap, sync mutex, `archived = 1` skip rule, revoked-token banner, 15-min scheduler, [docs/kobo-dropbox-sync.md](docs/kobo-dropbox-sync.md)).
- [x] **Native KOReader Plugin & Study Digest EPUB:** Full offline-first plugin at `koreader/moci.koplugin/` (`_meta.lua`, `moci_core.lua`, `moci_sync.lua`, `moci_study.lua`, `moci_clusters.lua`, `main.lua`) with 1-tap `syncAll()`, offline review queue + Undo, Dispatcher gesture actions (`moci_study`, `moci_sync`, `moci_download_digest`), pure-Python EPUB 3 generator (`GET /api/digest.epub`, `backend/services/digest_epub.py`), immediate `ReaderUI:showReader()` open prompt, and setup guide ([docs/kobo-plugin-setup.md](docs/kobo-plugin-setup.md)).
- [x] **Frontend, PWA & Kobo E-Ink Browser (`?eink=1`) Polish:** Fold-aware card layout (LLM first on mobile/E-Ink, collapsible CC-CEDICT senses, rating bar above sibling chips), 1-tap `Undo`, daily new-card cap + anti-interference spacing, `?eink=1` QtWebKit guardrails & inline panels, modal shortcut isolation, and PWA `manifest.webmanifest` + icons + SW cache.
- [x] **Portable Deployment, Auth & Backups:** Multi-stage `Dockerfile` + `docker-compose.yml` ready for Home Mac/Server behind **Tailscale Funnel or Cloudflare Tunnel** (portable to Fly.io/VPS by moving `/data` + `.env`), passphrase cookie auth (JSON + Kobo HTML form with `"Show passphrase"` + `?eink=1` redirect), Bearer token auth + `backend/cli.py`, CSRF/rate-limiting, and automated daily WAL-safe SQLite backups (`backend/services/backup.py`).

**Verified Phase 2 Test & Gate Results:**
- **30/30 pytest** backend/integration tests passing (`tests/test_backend_core.py`, `tests/test_sync_and_enrichment.py`, `tests/test_kobo_plugin_api.py` covering migration parity, shared SRS/Undo/idempotency, auth/CSRF/rate-limiting, Dropbox & `kobo_plugin` direct sync, enrichment/clustering, and EPUB 3 digest generation).
- **37/37 cross-language FSRS golden-vector parity** verified identically across Python (`backend/srs.py`), TypeScript (`web/src/lib/srs.ts`), and Lua (`koreader/moci.koplugin/moci_core.lua`).
- **14/14 standalone Lua VM tests** passing (`tests/test_moci_lua.lua` covering Lua FSRS parity, study queue scoping/anti-interference, offline pending queue + Undo, card/cluster formatters, and KOReader SQLite row mapping).

---

### Phase 3 — Mobile & Desktop Text Capture (End-to-End)
**Goal:** Add zero-friction Chinese text capture from iPhone and Mac on top of the live Phase 2 app and verify end-to-end.

**Deliverables:**
1. `POST /api/capture/text` (OpenCC `tw2s` Traditional→Simplified normalization, WeChat/Kindle quote boilerplate stripping, `extractCandidates: true` learner-value ranking, mandatory per-context polyphone/sense enrichment) + `PATCH/DELETE /api/contexts/{id}`.
2. **Apple Shortcut (`Save to MoCi`)** documented in `docs/shortcuts.md` (iCloud-synced across iPhone Share Sheet/Clipboard & Mac Services/`⌘⇧M`): `<5s` zero-prompt save for ≤6 CJK chars, ranked candidate picker for full sentences.
3. **Desktop Browser Bookmarklet** + `/capture` popup route (block-level sentence extraction, CSP-safe cookie submission, `Enter` to save & close).
4. **In-App `+ Add Word` Modal** (Text/Manual tab) + **Multi-Context UI** (`1 / N contexts ▸` live switcher updating sentence, `contextMeaning`, and polyphone reading; `Seen 2+×` badge/filter; `sourceType` filter chips; `"Recently Captured (7d)"` scope).

**End-to-End Acceptance Criteria (Phase 3 Gate):**
- Highlighting a Chinese word (≤6 chars) on iPhone Safari/WeChat or Mac and invoking the Shortcut saves it in `<5s` with zero extra prompts, returns CC-CEDICT notification text immediately, and hydrates Gemini enrichment automatically.
- Highlighting a full sentence triggers `extractCandidates: true`, ranks unseen/lower-Zipf words first, and saves the chosen word with the cleaned surrounding sentence.
- Capturing a Traditional Chinese word (`鋒利`) merges into Simplified `锋利` without duplicating cards; re-capturing an existing Kobo word appends a second `word_contexts` row (with its own `contextMeaning` and polyphone reading if different) without resetting `srs_state`, and cycling `1 / N contexts` updates the flashcard live.
- Desktop bookmarklet extracts the full enclosing sentence (even when selection sits inside an inline `<span>`/`<a>`) on strict-CSP pages via `/capture` popup without errors.
- Deleting a bad context via `DELETE /api/contexts/{id}` preserves the word and its SRS schedule.

---

### Phase 4 — YouTube Video Capture (End-to-End)
**Goal:** Add YouTube Chinese vocabulary capture with automatic transcript extraction, pinyin matching, and clickable timestamp deep-links, verified end-to-end.

**Deliverables:**
1. `POST /api/capture/video` (`backend/services/video_capture.py`): YouTube-only URL extraction & strict SSRF allowlist, oEmbed metadata, `youtube-transcript-api` Chinese captions (`manual_cc` preferred over `auto_cc`), OpenCC `tw2s` normalization, uncapped exact CJK search + pinyin fuzzy matcher (±45s around timestamp or ≤15m full video), unpunctuated `auto_cc` char-window trimming, `-2s` lead-in `?t=...s` deep-link, stateless 2-step candidate confirmation, and graceful manual fallback.
2. **iPhone & Mac YouTube Share Shortcut** (accepts YouTube Share URL + word/pinyin + flexible timestamp) + **zero-selection YouTube bookmarklet** reading `video.currentTime` + **From YouTube** tab in `+ Add Word` modal.
3. **Video Card UI:** Clickable timestamp chip (`▶ 02:24`) pinned outside truncated titles on iPhone/Mac, and static non-navigating badge (`YouTube · 02:24`) in `?eink=1`.

**End-to-End Acceptance Criteria (Phase 4 Gate):**
- Sharing a YouTube URL + Chinese word (across both short and >30-min videos, including Taiwanese Traditional captions) extracts the Simplified-normalized spoken sentence and saves a clickable `?t=...s` deep-link that jumps right before the line.
- Sharing a YouTube URL + pinyin + approximate timestamp (`14:32`) returns ranked phonetic candidates from nearby captions and saves the selected word cleanly.
- Capturing from a captionless YouTube video degrades gracefully (`status: "saved_without_captions"` or pinyin CEDICT fallback) while still preserving the video title, channel, and clickable timestamp deep-link.
- On `?eink=1`, YouTube cards display static non-navigating timestamp metadata without breaking Kobo's browser or clipping timestamps.

---

## 11. Hosting Portability Reference

Because MoCi is packaged as a single-container Docker app with one persistent `/data` directory:

| Hosting Setup | Monthly Cost | YouTube Captions | Effort to Move |
|---|---|---|---|
| **Home Mac/Server + Tailscale Funnel / Cloudflare Tunnel (Selected)** | $0 | Residential IP (high reliability) | Baseline |
| **Future Cloud Migration (Fly.io / VPS + Caddy)** | ~$3–5 | Optional `YOUTUBE_PROXY_URL` if datacenter IP blocked | **~15 min:** copy `/data/moci.sqlite3` + `.env`, deploy same `Dockerfile`, update Shortcut/bookmarklet base URL |
