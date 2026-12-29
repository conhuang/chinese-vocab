# MoCi Native KOReader Plugin Setup (`moci.koplugin`)

`moci.koplugin` brings your MoCi Chinese vocabulary flashcards, FSRS spaced repetition, semantic/contrast clusters, one-tap two-way sync, and Study Digest EPUBs directly into **KOReader** on your Kobo e-reader — working **100% offline** during reading sessions.

---

## 1. Prerequisites

- A Kobo e-reader with **KOReader** installed (typically at `.adds/koreader/` on the Kobo USB drive).
- A running MoCi Phase 2 server reachable over Wi-Fi (LAN IP, Tailscale, or public HTTPS domain).

---

## 2. Generate a Bearer API Token on Your Server

On your MoCi server (or local machine running the backend), create a dedicated revocable Bearer token for your Kobo:

```bash
python -m backend.cli create-token --label "Kobo"
```

Copy the printed token string (it is only displayed once). You can revoke it later at any time with `python -m backend.cli revoke-token`.

*(If `MOCI_AUTH_ENABLED=false` on a private local LAN server, you can leave the token field blank.)*

---

## 3. Install `moci.koplugin` via USB

1. Connect your Kobo to your computer over USB and mount the Kobo storage volume (e.g. `KOBOeReader`).
2. Copy the entire `koreader/moci.koplugin/` directory from this repository into KOReader's plugins directory:
   ```text
   <Kobo USB Root>/.adds/koreader/plugins/moci.koplugin/
   ├── _meta.lua
   ├── main.lua
   ├── moci_clusters.lua
   ├── moci_core.lua
   ├── moci_study.lua
   └── moci_sync.lua
   ```
   > **macOS note:** `.adds` is a hidden folder in Finder. Press `Cmd + Shift + .` in Finder to reveal hidden folders, or copy via Terminal:
   > ```bash
   > cp -R koreader/moci.koplugin /Volumes/KOBOeReader/.adds/koreader/plugins/
   > ```
3. Safely eject your Kobo and restart KOReader.

---

## 4. Configure Server URL & Token in KOReader

1. Open KOReader (works in both **File Manager** and **Reader** views).
2. Tap the top menu bar → **Tools** (wrench icon) → **MoCi Chinese Vocab** → **Settings**.
3. Fill in:
   - **Server URL:** e.g. `https://moci.yourdomain.com` or `http://192.168.1.42:8000` (no trailing slash needed).
   - **Bearer Token:** paste the token from Step 2.
   - **Daily New Card Cap:** default `15` (`0` for unlimited).
   - **Study Digest EPUB Folder:** defaults to KOReader's data folder (`.../moci_digests`), or point it to your Kobo books folder (e.g. `/mnt/onboard/Books/MoCi`) so digests appear right alongside your ebooks.
4. Tap **Save**. Settings are persisted to KOReader's `settings/moci_settings.lua`.

---

## 5. First Sync & Offline Study Workflow

### Initial Sync
Tap **Tools → MoCi Chinese Vocab → Sync with MoCi Server**.
KOReader will automatically turn on Wi-Fi if needed (`NetworkMgr:runWhenOnline`) and perform a 4-step sync:
1. Reads KOReader's `settings/vocabulary_builder.sqlite3` (**strictly read-only**) and uploads new lookups to `POST /api/sync/kobo-words`.
2. Flushes any queued offline FSRS reviews (`moci_pending_reviews.json`) to `POST /api/srs/review` (idempotent via `clientReviewId`).
3. Pulls the latest deck from `GET /api/dataset` (using `ETag` / `304 Not Modified` caching) into `moci_cache.json`.
4. Pulls shared FSRS state from `GET /api/srs` so progress stays in sync with your phone and desktop browser.

### Studying Offline
- **Tools → MoCi Chinese Vocab → Study Now (Priority Queue)**:
  - Due reviews appear first, followed by high-priority unseen words with anti-interference spacing.
  - **Front:** Headword, badges, book context sentence with `【target】` highlight, `[Pinyin Hint]`, `[Show Answer]`.
  - **Back:** Tone-numbered pinyin (`tòu4 guò4`), LLM Contextual Explanation & Usage, CC-CEDICT glosses & measure words, Contrast & Nuance, shared morphemes & cluster siblings, and 4 FSRS rating buttons (`Again`, `Hard`, `Good`, `Easy`) plus `Undo Last`.
  - Every review is saved locally immediately — turn Wi-Fi off and study anywhere, then tap **Sync** later!
- **Tools → MoCi Chinese Vocab → Browse Clusters & Tiers**:
  - Study by **Priority Tier (1–4)**, browse **Semantic & Contrast Clusters** (read Contrast Guides in a clean e-ink viewer or tap **Study This Cluster**), browse **Shared-Character Morpheme Families**, or filter by **Book**.

### Study Digest EPUBs
Tap **Tools → MoCi Chinese Vocab → Download Study Digest EPUB** (or download a cluster-specific digest from inside any Semantic Cluster view). MoCi downloads a freshly generated e-ink-formatted EPUB from `GET /api/digest.epub` and offers to open it immediately in KOReader.

---

## 6. Bind 1-Tap Gestures (Optional, Recommended)

`moci.koplugin` registers three native KOReader Dispatcher actions so you can launch study or sync with a single corner tap or swipe:

1. Open **Top Menu → Gear (Settings) → Taps and gestures → Gesture manager**.
2. Pick a gesture (e.g. **Top-right corner tap** or **Two-finger swipe up**).
3. Choose **General** and select one of:
   - **MoCi: Study Priority Queue** (`moci_study`)
   - **MoCi: Sync with Server** (`moci_sync`)
   - **MoCi: Download Study Digest EPUB** (`moci_download_digest`)

---

## 7. Troubleshooting

- **`Authentication failed (401)`**: Re-check the Bearer token in **MoCi → Settings** (make sure there are no extra spaces or line breaks), or mint a fresh token via `python -m backend.cli create-token --label "Kobo"`.
- **`No local MoCi vocabulary deck found yet`**: Run **Sync with MoCi Server** once while online to populate `moci_cache.json`.
- **Running Lua unit tests locally (development)**:
  ```bash
  luajit tests/test_moci_lua.lua
  # or
  lua tests/test_moci_lua.lua
  ```
