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

## Running Locally (Development)

### 1. Re-run the Phase 1 data pipeline (optional)
```bash
.venv/bin/python pipeline/process_vocab.py
```

### 2. Start the backend & Vite dev server
```bash
# Terminal 1: FastAPI backend (port 8000)
.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1

# Terminal 2: Vite frontend with /api proxy (port 5173)
cd web && npm run dev
```
Open `http://localhost:5173` (or `http://localhost:5173/?eink=1` for Kobo E-Ink mode).

---

## Persistent Local Server Setup (macOS `launchd` + Tailscale Funnel)

This setup runs MoCi natively on macOS in the background (auto-starts on login, auto-restarts on crash, zero Docker overhead) and exposes it over HTTPS via **Tailscale Funnel** so your iPhone, desktop, and Kobo KOReader can reach it from anywhere.

> **Security note:** Never commit `.env`, your login passphrase, or Bearer API tokens to git. Store credentials in a password manager.

### 1. Build the Frontend Bundle
FastAPI serves the compiled React/Vite app from `web/dist` automatically:
```bash
cd web && npm run build
```

### 2. Configure Production Auth in `.env`
Copy `.env.example` to `.env` if you haven't already, set your `GEMINI_API_KEY` and Dropbox credentials, then enable authentication:

```bash
# Generate an scrypt hash for your browser login passphrase
.venv/bin/python -m backend.cli hash-passphrase
```

Update `.env` with:
```dotenv
MOCI_ENV=production
MOCI_AUTH_ENABLED=true
MOCI_PASSPHRASE_HASH=<scrypt hash printed above>
MOCI_TRUSTED_PROXY_HEADER=X-Forwarded-For
# Leave MOCI_COOKIE_SECURE empty to auto-detect HTTPS via X-Forwarded-Proto
MOCI_COOKIE_SECURE=
```
Lock down `.env` file permissions:
```bash
chmod 600 .env
```

Generate revocable Bearer API tokens for non-browser clients (e.g., Kobo KOReader plugin, Apple Shortcuts):
```bash
.venv/bin/python -m backend.cli create-token --label "Kobo KOReader"
.venv/bin/python -m backend.cli create-token --label "iOS Shortcut"
```

### 3. Install the macOS `launchd` Background Service
Create `~/Library/LaunchAgents/com.moci.server.plist` (replace `<USER>` and `<REPO_PATH>` with your actual username and repo path):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.moci.server</string>

    <key>ProgramArguments</key>
    <array>
        <string><REPO_PATH>/.venv/bin/uvicorn</string>
        <string>backend.main:app</string>
        <string>--host</string>
        <string>127.0.0.1</string>
        <string>--port</string>
        <string>8000</string>
        <string>--workers</string>
        <string>1</string>
        <string>--proxy-headers</string>
        <string>--forwarded-allow-ips</string>
        <string>127.0.0.1</string>
    </array>

    <key>WorkingDirectory</key>
    <string><REPO_PATH></string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string><REPO_PATH>/.venv/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>

    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>5</integer>

    <key>StandardOutPath</key>
    <string>/Users/<USER>/Library/Logs/moci-server.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/<USER>/Library/Logs/moci-server.err.log</string>
</dict>
</plist>
```

> **Important:** Always keep `--workers 1` (required for MoCi's in-process SQLite write lock, enrichment worker, and background scheduler) and bind to `127.0.0.1` so public traffic only enters through the HTTPS tunnel.

Validate and start the service:
```bash
plutil -lint ~/Library/LaunchAgents/com.moci.server.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.moci.server.plist
curl -sS http://127.0.0.1:8000/api/health
```

### 4. Expose Over HTTPS with Tailscale Funnel
1. Install the **Tailscale** macOS app (Mac App Store or [tailscale.com/download/mac](https://tailscale.com/download/mac)) and sign in.
2. Start Funnel in the background (if prompted the first time, open the printed Tailscale Admin link to enable Funnel on your tailnet):
   ```bash
   tailscale funnel --bg 8000
   ```
3. Verify your public HTTPS URL (`https://<your-mac>.<tailnet>.ts.net`):
   ```bash
   tailscale funnel status
   curl -sS https://<your-mac>.<tailnet>.ts.net/api/health
   ```

### Monitoring
- **Live server logs** (startup, HTTP requests, syncs, and errors; `uvicorn` writes access logs to stderr):
  ```bash
  tail -f ~/Library/Logs/moci-server.err.log ~/Library/Logs/moci-server.log
  ```
- **`launchd` service state, PID, and restart count:**
  ```bash
  launchctl print gui/$(id -u)/com.moci.server | grep -E 'state =|pid =|runs =|last exit'
  ```
- **App health, enrichment queue, and last Dropbox sync:**
  ```bash
  curl -s http://127.0.0.1:8000/api/health | python3 -m json.tool
  # Or end-to-end over HTTPS:
  curl -s https://<your-mac>.<tailnet>.ts.net/api/health | python3 -m json.tool
  ```
- **Tailscale Funnel status:**
  ```bash
  tailscale funnel status
  ```
- **CPU / memory usage:**
  ```bash
  ps -o pid,%cpu,%mem,etime,command -p $(lsof -tiTCP:8000 -sTCP:LISTEN)
  ```
  *(Or open macOS **Activity Monitor** and search `Python` / `uvicorn`.)*

### Day-to-Day Operations
- **Restart server** (after backend or `.env` changes):
  ```bash
  launchctl kickstart -k gui/$(id -u)/com.moci.server
  ```
- **Stop & unload service:**
  ```bash
  launchctl bootout gui/$(id -u)/com.moci.server
  ```
- **Update frontend after `web/src` edits:**
  ```bash
  (cd web && npm run build)
  ```
- **Reset login passphrase** (`.env` only stores the one-way `scrypt` hash):
  ```bash
  .venv/bin/python -m backend.cli hash-passphrase
  # Update MOCI_PASSPHRASE_HASH in .env, then restart the service
  ```
- **Disable Tailscale Funnel:**
  ```bash
  tailscale funnel --https=443 off
  ```
- **Manage API tokens:**
  ```bash
  .venv/bin/python -m backend.cli list-tokens
  .venv/bin/python -m backend.cli revoke-token <hash-prefix>
  ```
- **Alternative (Docker Compose):** You can also run MoCi in Docker via `docker compose up -d` using `Dockerfile` and `docker-compose.yml`.

### Companion Setup Guides
- **Kobo KOReader Native Plugin (`moci.koplugin`):** [`docs/kobo-plugin-setup.md`](docs/kobo-plugin-setup.md)
- **Dropbox KOReader Cloud Sync:** [`docs/kobo-dropbox-sync.md`](docs/kobo-dropbox-sync.md)
- **Full Technical Specification:** [`SPEC.md`](SPEC.md)

## Phased Roadmap

- **Phase 2 — Zero-Touch Sync & Auto-Enrichment**:
  - Enable KOReader Cloud Sync (Dropbox or WebDAV) + auto-sync plugin on Kobo.
  - Run a scheduled sync watcher that pulls updated `vocabulary_builder.sqlite3`, calls `pipeline/enrich_llm.py` (Gemini API) on *only* newly added words, and regenerates `vocab_data.json`.
- **Phase 3 — Hosted Deployment & Cross-Device SRS Sync**:
  - Deploy the web app + lightweight cloud store (e.g., Cloudflare Workers/D1 or Supabase/Firebase) so review progress syncs automatically across phone, desktop, and Kobo browser.
