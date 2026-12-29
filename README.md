# 墨词 MoCi — Kobo Chinese Vocab Studio

Automated priority-first, cluster-aware Chinese vocabulary study app built from KOReader's `vocabulary_builder.sqlite3`.

## Phase 1 Prototype (Current)

- **Deterministic Pipeline** (`pipeline/process_vocab.py`):
  - Reads `vocabulary_builder.sqlite3` (349 Simplified Chinese words + exact surrounding Kobo book sentences).
  - Scores every word (0–100) using a transparent blend of:
    1. **Real-world corpus frequency** (`wordfreq` Chinese Zipf scale, with idiom tokenization safeguards).
    2. **Practical utility & HSK 3.0 band** (rescues high-utility idioms while deprioritizing niche genre jargon).
    3. **Personal morpheme leverage** (boosts words sharing productive characters across your saved deck).
  - Groups words into **16 semantic & near-synonym clusters** (with explicit contrast guides for confusable pairs like `犀利 vs 锋利`, `鸟瞰 vs 俯瞰`, `动荡 vs 动摇 vs 颠覆`, `贪污 vs 挪用`) AND **shared-character morpheme families** (e.g., `重`, `沉`, `直`, `裁`, `透`, `利`).
  - Generates tone-colored pinyin with context-accurate polyphone overrides (e.g., `刹住 shāzhù` vs `刹那 chànà`, `创伤 chuāngshāng`, `薄膜 bómó`, `密钥 mìyào`).
- **Responsive + Kobo E-Ink Web App** (`web/`):
  - **Study View**: Priority → Cluster FSRS-inspired spaced repetition queue, book-sentence context on front, tone-colored pinyin, contextual definitions, contrast callouts, and sibling cluster/morpheme links.
  - **Clusters View**: Dual explorer for Semantic/Contrast Clusters and Shared-Character Morpheme Families with one-tap "Study Cluster".
  - **Priority List**: Searchable, paginated table of all 349 words filterable by Tier (1–4), source book, and mastery status.
  - **Kobo E-Ink Mode**: High-contrast `#000`/`#FFF`, 2px crisp borders, zero CSS animations/shadows, tone numbers alongside tone marks, and pagination. Toggle in the header or bookmark `/?eink=1`.

## Running Locally

### 1. Re-run the data pipeline (after updating `vocabulary_builder.sqlite3`)
```bash
.venv/bin/python pipeline/process_vocab.py
```

### 2. Start the web app
```bash
cd web
npm run dev
```
Open `http://localhost:5173` (or `http://localhost:5173/?eink=1` for Kobo E-Ink mode).

## Phased Roadmap

- **Phase 2 — Zero-Touch Sync & Auto-Enrichment**:
  - Enable KOReader Cloud Sync (Dropbox or WebDAV) + auto-sync plugin on Kobo.
  - Run a scheduled sync watcher that pulls updated `vocabulary_builder.sqlite3`, calls `pipeline/enrich_llm.py` (Gemini API) on *only* newly added words, and regenerates `vocab_data.json`.
- **Phase 3 — Hosted Deployment & Cross-Device SRS Sync**:
  - Deploy the web app + lightweight cloud store (e.g., Cloudflare Workers/D1 or Supabase/Firebase) so review progress syncs automatically across phone, desktop, and Kobo browser.
