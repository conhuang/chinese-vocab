PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

-- 0. Monotonic application metadata (ETag versioning, schema version, daily quota counters)
CREATE TABLE IF NOT EXISTS app_meta (
    key                   TEXT PRIMARY KEY,
    value                 TEXT NOT NULL
);

INSERT OR IGNORE INTO app_meta (key, value) VALUES ('schema_version', '1');
INSERT OR IGNORE INTO app_meta (key, value) VALUES ('dataset_version', '1');
INSERT OR IGNORE INTO app_meta (key, value) VALUES ('gemini_words_today_date', '');
INSERT OR IGNORE INTO app_meta (key, value) VALUES ('gemini_words_today_count', '0');

-- 1. Semantic & near-synonym clusters (dynamic: supports spawning & splitting)
CREATE TABLE IF NOT EXISTS semantic_clusters (
    id                          TEXT PRIMARY KEY,
    name                        TEXT NOT NULL,
    zh_name                     TEXT NOT NULL,
    summary                     TEXT NOT NULL DEFAULT '',
    contrast_guides_json        TEXT NOT NULL DEFAULT '[]',
    word_count_at_guide_refresh INTEGER NOT NULL DEFAULT 0,
    is_active                   INTEGER NOT NULL DEFAULT 1,
    created_at                  INTEGER NOT NULL,
    updated_at                  INTEGER NOT NULL
);

-- 2. Canonical vocabulary headwords (one row per Simplified Chinese word)
CREATE TABLE IF NOT EXISTS words (
    id                    TEXT PRIMARY KEY,
    word                  TEXT NOT NULL UNIQUE,
    seq                   INTEGER NOT NULL DEFAULT 0,
    pinyin                TEXT NOT NULL DEFAULT '',
    syllables_json        TEXT NOT NULL DEFAULT '[]',
    pinyin_override       TEXT,
    pos                   TEXT NOT NULL DEFAULT '',
    meaning               TEXT NOT NULL DEFAULT '',
    context_meaning       TEXT NOT NULL DEFAULT '',
    usage_note            TEXT NOT NULL DEFAULT '',
    full_expression       TEXT,
    hsk                   INTEGER NOT NULL DEFAULT 0,
    usefulness            INTEGER NOT NULL DEFAULT 3,
    register              TEXT NOT NULL DEFAULT 'general',
    zipf                  REAL NOT NULL DEFAULT 0.0,
    char_zipf             REAL NOT NULL DEFAULT 0.0,
    priority_score        REAL NOT NULL DEFAULT 0.0,
    priority_tier         INTEGER NOT NULL DEFAULT 3,
    score_breakdown_json  TEXT NOT NULL DEFAULT '{}',
    priority_rank         INTEGER NOT NULL DEFAULT 0,
    study_order           INTEGER NOT NULL DEFAULT 0,
    cluster_id            TEXT REFERENCES semantic_clusters(id),
    contrast_words_json   TEXT NOT NULL DEFAULT '[]',
    contrast_note         TEXT NOT NULL DEFAULT '',
    dictionary_json       TEXT NOT NULL DEFAULT '{}',
    primary_context_id    INTEGER,
    enrichment_status     TEXT NOT NULL DEFAULT 'pending'
                          CHECK (enrichment_status IN ('pending','enriching','ready','failed')),
    enrichment_error      TEXT,
    enrichment_attempts   INTEGER NOT NULL DEFAULT 0,
    next_enrichment_at    INTEGER NOT NULL DEFAULT 0,
    enriched_model        TEXT,
    enriched_at           INTEGER,
    archived              INTEGER NOT NULL DEFAULT 0,
    created_at            INTEGER NOT NULL,
    updated_at            INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_words_enrichment ON words(enrichment_status, next_enrichment_at) WHERE archived = 0;
CREATE INDEX IF NOT EXISTS idx_words_cluster    ON words(cluster_id)        WHERE archived = 0;
CREATE INDEX IF NOT EXISTS idx_words_priority   ON words(priority_tier, study_order) WHERE archived = 0;

-- 3. Multi-source encounters / contexts (1..N per word, polyphone-aware)
CREATE TABLE IF NOT EXISTS word_contexts (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    word_id                   TEXT NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    source_type               TEXT NOT NULL CHECK (source_type IN ('kobo','text','video','manual')),
    source_title              TEXT NOT NULL,
    source_author             TEXT,
    source_url                TEXT,
    prev_context              TEXT NOT NULL DEFAULT '',
    matched_text              TEXT NOT NULL,
    next_context              TEXT NOT NULL DEFAULT '',
    full_context              TEXT NOT NULL DEFAULT '',
    context_meaning           TEXT,
    pinyin_override           TEXT,
    syllables_json            TEXT,
    context_enrichment_status TEXT NOT NULL DEFAULT 'ready'
                              CHECK (context_enrichment_status IN ('pending','enriching','ready','failed')),
    video_platform            TEXT CHECK (video_platform IN ('youtube') OR video_platform IS NULL),
    video_id                  TEXT,
    video_timestamp_sec       INTEGER,
    caption_source            TEXT CHECK (caption_source IN ('manual_cc','auto_cc','manual_fallback') OR caption_source IS NULL),
    koreader_create_time      INTEGER,
    koreader_review_time      INTEGER,
    koreader_due_time         INTEGER,
    koreader_review_count     INTEGER NOT NULL DEFAULT 0,
    koreader_streak_count     INTEGER NOT NULL DEFAULT 0,
    dedup_hash                TEXT NOT NULL UNIQUE,
    captured_at               INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contexts_word     ON word_contexts(word_id, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_contexts_source   ON word_contexts(source_type, source_title);
CREATE INDEX IF NOT EXISTS idx_contexts_enrich   ON word_contexts(context_enrichment_status) WHERE context_enrichment_status = 'pending';

-- 4. Shared FSRS-inspired SRS state (unreviewed/'new' cards have no row, matching srs.ts)
CREATE TABLE IF NOT EXISTS srs_state (
    word_id               TEXT PRIMARY KEY REFERENCES words(id) ON DELETE CASCADE,
    status                TEXT NOT NULL CHECK (status IN ('learning','review','mastered')),
    reps                  INTEGER NOT NULL DEFAULT 0,
    lapses                INTEGER NOT NULL DEFAULT 0,
    stability             REAL NOT NULL DEFAULT 0.0,
    difficulty            REAL NOT NULL DEFAULT 5.0,
    interval_days         REAL NOT NULL DEFAULT 0.0,
    due_at                INTEGER NOT NULL,
    last_reviewed_at      INTEGER NOT NULL,
    updated_at            INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_srs_due ON srs_state(due_at);

-- 5. Append-only review history (idempotent retries, 1-tap Undo, analytics, FSRS calibration)
CREATE TABLE IF NOT EXISTS review_logs (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    client_review_id      TEXT UNIQUE,
    word_id               TEXT NOT NULL REFERENCES words(id) ON DELETE CASCADE,
    rating                TEXT NOT NULL CHECK (rating IN ('again','hard','good','easy')),
    reviewed_at           INTEGER NOT NULL,
    prev_state_json       TEXT,
    new_stability         REAL,
    new_due_at            INTEGER,
    undone_at             INTEGER,
    client_surface        TEXT NOT NULL DEFAULT 'unknown'
                          CHECK (client_surface IN ('ios','desktop','kobo','unknown'))
);
CREATE INDEX IF NOT EXISTS idx_review_logs_time ON review_logs(reviewed_at DESC);

-- 6. Sync run audit log (Dropbox KOReader sync state)
CREATE TABLE IF NOT EXISTS sync_runs (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    source                TEXT NOT NULL,
    remote_rev            TEXT,
    remote_content_hash   TEXT,
    status                TEXT NOT NULL CHECK (status IN ('running','skipped','success','failed')),
    words_added           INTEGER NOT NULL DEFAULT 0,
    contexts_added        INTEGER NOT NULL DEFAULT 0,
    error_message         TEXT,
    started_at            INTEGER NOT NULL,
    finished_at           INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sync_runs_latest ON sync_runs(source, started_at DESC);

-- 7. Single-user authentication sessions & API tokens
CREATE TABLE IF NOT EXISTS auth_tokens (
    token_hash            TEXT PRIMARY KEY,
    kind                  TEXT NOT NULL CHECK (kind IN ('session_cookie','api_token')),
    label                 TEXT NOT NULL,
    created_at            INTEGER NOT NULL,
    last_used_at          INTEGER,
    expires_at            INTEGER,
    revoked_at            INTEGER
);
