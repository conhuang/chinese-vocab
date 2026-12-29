# Kobo KOReader Dropbox Sync & Home HTTPS Tunnel Guide

This guide walks through setting up zero-touch **Kobo KOReader → Dropbox → 墨词 MoCi** vocabulary sync and exposing your Home Mac / server over HTTPS for iPhone, Mac, and Kobo E-Ink browser access.

---

## 1. Create a Least-Privilege Dropbox App & Refresh Token

Dropbox access tokens expire every ~4 hours. MoCi uses an OAuth2 **offline refresh token** (`DROPBOX_REFRESH_TOKEN`) to mint fresh short-lived access tokens automatically.

### Step 1.1 — Create the App in Dropbox Console
1. Open the [Dropbox App Console](https://www.dropbox.com/developers/apps) and click **Create app**.
2. Choose:
   - **API:** Scoped access
   - **Access type:**
     - **App folder** (recommended if KOReader writes to `/Apps/KOReader/...` via the same app) **or** **Full Dropbox** (required if KOReader uses its own built-in Dropbox integration writing to `/Apps/KOReader/vocabulary_builder.sqlite3` or a custom folder like `/KOReader/vocab/`).
   - **App name:** e.g. `MoCi-Vocab-Sync`
3. Open the **Permissions** tab and enable only the minimum required scopes:
   - `files.metadata.read`
   - `files.content.read`
   - *(Optional)* `files.content.write` — only needed if you later enable encrypted off-site backups to Dropbox.
4. Click **Submit** at the bottom of the Permissions tab.
5. Open the **Settings** tab and copy:
   - **App key** → `DROPBOX_APP_KEY`
   - **App secret** → `DROPBOX_APP_SECRET`

### Step 1.2 — Generate an Offline Refresh Token (One-Time)
1. Replace `<APP_KEY>` below and open this URL in your browser:
   ```text
   https://www.dropbox.com/oauth2/authorize?client_id=<APP_KEY>&token_access_type=offline&response_type=code
   ```
2. Approve the app. Dropbox will display an **authorization code** (`<AUTH_CODE>`).
3. Exchange the authorization code for a refresh token using `curl` (do this within a few minutes before the code expires):
   ```bash
   curl https://api.dropboxapi.com/oauth2/token \
     -d code=<AUTH_CODE> \
     -d grant_type=authorization_code \
     -u "<APP_KEY>:<APP_SECRET>"
   ```
4. From the JSON response, copy the `"refresh_token"` value into `.env` as `DROPBOX_REFRESH_TOKEN`.

> **Security tip:** Keep `.env` out of git (it is gitignored). If you ever revoke access in Dropbox Account Settings → Connected Apps, MoCi detects `invalid_grant`, pauses automatic retries, and displays a banner in **Stats** prompting you to generate a new refresh token.

---

## 2. Configure KOReader Cloud Sync on Your Kobo

1. On your Kobo inside **KOReader**, open the top menu:
   - **Tools (wrench icon) → Cloud storage → + (Add)** → choose **Dropbox**.
   - Sign in and point it to your Dropbox sync folder (for example `/Apps/KOReader` or `/KOReader`).
2. Open **Tools → Vocabulary builder → Settings**:
   - Enable **Sync with cloud storage** and pick your configured Dropbox account/folder so KOReader uploads `vocabulary_builder.sqlite3` to the exact path set in `DROPBOX_VOCAB_PATH` (default: `/Apps/KOReader/vocabulary_builder.sqlite3`).
   - Enable **Auto-sync** (sync on book close / Wi-Fi connect) so new dictionary lookups upload automatically whenever your Kobo connects to Wi-Fi.
3. Look up a word in any Chinese book, tap **Add to vocabulary builder**, and trigger a manual sync once in KOReader to confirm `vocabulary_builder.sqlite3` appears in Dropbox.

### Verify the Dropbox File Path
Confirm the exact path in Dropbox Web matches `DROPBOX_VOCAB_PATH` in `.env`:
- Leading slash required: `/Apps/KOReader/vocabulary_builder.sqlite3`
- If using an **App folder** Dropbox app, the path is relative to the app folder (e.g. `/vocabulary_builder.sqlite3`).

---

## 3. Configure MoCi `.env` & Verify Sync

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

Key variables for Phase 2:
```dotenv
MOCI_DATA_DIR=./data
MOCI_ENV=production

# Auth (generate hash with: .venv/bin/python -m backend.cli hash-passphrase)
MOCI_AUTH_ENABLED=true
MOCI_PASSPHRASE_HASH=<scrypt-hash>
MOCI_API_TOKEN=<random-token>

# Gemini Enrichment
GEMINI_API_KEY=<your-gemini-key>
GEMINI_MODEL=gemini-helium
GEMINI_THINKING_LEVEL=low
GEMINI_FALLBACK_MODELS=gemini-4-helium,gemini-3.5-flash-lite,gemini-2.5-flash
GEMINI_MAX_WORDS_PER_DAY=500

# Dropbox Kobo Sync
DROPBOX_APP_KEY=<your-app-key>
DROPBOX_APP_SECRET=<your-app-secret>
DROPBOX_REFRESH_TOKEN=<your-refresh-token>
DROPBOX_VOCAB_PATH=/Apps/KOReader/vocabulary_builder.sqlite3
DROPBOX_SYNC_INTERVAL_MINUTES=15
```

### How Sync Behaves
- **Zero-bandwidth polling:** Every `DROPBOX_SYNC_INTERVAL_MINUTES` (default 15 min), MoCi checks Dropbox `get_metadata` `content_hash`. If the file hasn't changed, it logs `status = "skipped"` with **0 bytes downloaded and 0 Gemini calls**.
- **On-demand sync:** Open **Stats → Sync Kobo Now** (or `POST /api/sync/dropbox`). Concurrent clicks are prevented cleanly (`409 Conflict`).
- **Strictly additive & non-destructive:**
  - New words appear immediately using CC-CEDICT + `wordfreq` + `pypinyin` provisional scoring, then Gemini enriches them in the background.
  - Deleting a word in KOReader **never** deletes it from MoCi.
  - Archiving a word in MoCi (`archived = 1`) **never** resurrects it on future Dropbox syncs.
  - MoCi SRS progress (`srs_state`) is **never** overwritten by KOReader review metadata.
- **Note on KOReader's upstream SQLite schema:** KOReader stores one row per unique word (`PRIMARY KEY(word)`). If you look up the same word in a second book *after* MoCi has synced the first encounter, MoCi's additive `dedup_hash` preserves both encounters.

---

## 4. Run with Docker Compose on Home Mac / Server

Ensure your Phase 1 database is migrated into `./data/moci.sqlite3` first (if migrating from Phase 1):

```bash
.venv/bin/python -m backend.migrate_phase1
```

Then build and start the single-container app (`--workers 1` is baked into `Dockerfile`):

```bash
docker compose up -d --build
```

Verify health:
```bash
curl http://127.0.0.1:8000/api/health
```

> **Backups:** MoCi automatically runs a daily WAL-safe SQLite snapshot into `./data/backups/moci-YYYY-MM-DD.sqlite3.gz` (retaining 7 daily + 4 weekly backups). Because all persistent state lives in `./data`, moving to a cloud VPS or Fly.io later only requires copying `./data/moci.sqlite3` and `.env`.

---

## 5. Expose Over HTTPS (Home Mac / Server)

Choose either **Tailscale Funnel** (simplest zero-domain setup) or **Cloudflare Tunnel** (custom domain). Always set `MOCI_AUTH_ENABLED=true` and `MOCI_PASSPHRASE_HASH` **before** enabling public HTTPS!

### Option A: Tailscale Funnel (Recommended — $0, No Custom Domain Needed)
1. Install [Tailscale](https://tailscale.com/download) on your Mac and enable **MagicDNS** + **HTTPS Certificates** + **Funnel** in the Tailscale Admin Console.
2. Expose local port `8000` over HTTPS:
   ```bash
   tailscale funnel 8000
   ```
3. Tailscale prints your public HTTPS URL:
   `https://<your-mac>.<your-tailnet>.ts.net`
4. In `.env`, set:
   ```dotenv
   MOCI_AUTH_ENABLED=true
   MOCI_COOKIE_SECURE=true
   ```
5. Restart `docker compose up -d`.

### Option B: Cloudflare Tunnel (Custom Domain — $0)
1. Install `cloudflared` on Mac:
   ```bash
   brew install cloudflared
   cloudflared tunnel login
   cloudflared tunnel create moci
   ```
2. Route a subdomain (e.g. `moci.yourdomain.com`) in Cloudflare DNS:
   ```bash
   cloudflared tunnel route dns moci moci.yourdomain.com
   ```
3. Create `~/.cloudflared/config.yml`:
   ```yaml
   tunnel: <TUNNEL_UUID>
   credentials-file: /Users/<you>/.cloudflared/<TUNNEL_UUID>.json

   ingress:
     - hostname: moci.yourdomain.com
       service: http://127.0.0.1:8000
     - service: http_status:404
   ```
4. Run as a background service:
   ```bash
   cloudflared service install
   ```
5. In `.env`, set:
   ```dotenv
   MOCI_AUTH_ENABLED=true
   MOCI_COOKIE_SECURE=true
   MOCI_TRUSTED_PROXY_HEADER=CF-Connecting-IP
   ```
6. Restart `docker compose up -d`.

---

## 6. Connect Your Devices

- **Kobo E-Ink Browser:**
  1. Open Kobo's Beta Features → Web Browser and visit `https://<your-moci-host>/?eink=1`.
  2. Enter your passphrase (use the **Show passphrase** checkbox on the E-Ink keyboard) and sign in. MoCi redirects back to `/?eink=1` with a 30-day `HttpOnly` cookie.
  3. Bookmark `https://<your-moci-host>/?eink=1`.
- **iPhone (iOS PWA):**
  1. Open `https://<your-moci-host>` in Safari → Sign in.
  2. Tap **Share → Add to Home Screen**.
- **Mac (Desktop PWA):**
  - Safari: **File → Add to Dock…**
  - Chrome: click the **Install App** icon in the address bar.

---

## 7. Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| `400 Dropbox credentials not configured` | Set `DROPBOX_APP_KEY`, `DROPBOX_APP_SECRET`, and `DROPBOX_REFRESH_TOKEN` in `.env` and restart MoCi. |
| Red banner: **Dropbox token revoked** | Re-run Step 1.2 to generate a new `DROPBOX_REFRESH_TOKEN`, update `.env`, and restart MoCi (or click **Sync Kobo Now** after updating). |
| `path/not_found` error in sync log | Verify `DROPBOX_VOCAB_PATH` matches the exact Dropbox location of `vocabulary_builder.sqlite3`. Remember App Folder apps use paths relative to their app folder. |
| Sync fails with `File exceeds 50 MB limit` | KOReader's `vocabulary_builder.sqlite3` is normally <1 MB. Check that `DROPBOX_VOCAB_PATH` isn't pointing to a large unrelated file. |
| Sync fails with `Corrupt SQLite` / `Missing vocabulary table` | KOReader may have uploaded a truncated file while Wi-Fi dropped; re-trigger Cloud Sync in KOReader and click **Sync Kobo Now**. |
| `409 Sync already in progress` | A scheduled or manual sync is currently running; wait a few seconds and refresh `GET /api/sync/status`. |
