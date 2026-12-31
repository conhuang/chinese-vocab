# Mobile & Desktop Text Capture Guide (Apple Shortcuts & Bookmarklet)

Save Chinese vocabulary to **墨词 MoCi** from iPhone, iPad, and Mac in **under 5 seconds** without manually copying definitions or sentences.

- **Short selections (≤ 6 Chinese characters):** Instant zero-prompt save via `POST /api/capture/text` with immediate CC-CEDICT notification (`Saved 犀利 (xī lì) — sharp; incisive`) and automatic background Gemini enrichment.
- **Full sentences (> 6 Chinese characters):** Automatically strips Chinese app share boilerplate (`来自微信读书`, `——摘自《书名》`, Kindle/Zhihu footers), extracts the book title, ranks unfamiliar words first (`extractCandidates: true`), and lets you pick 1+ words (or type a custom word) to save with the cleaned sentence.
- **Desktop web articles:** A CSP-safe browser bookmarklet captures your highlighted word **plus** the full enclosing sentence (even inside inline `<span>`/`<a>` tags), page title, and URL via MoCi's `/capture` popup.

---

## Prerequisites: Mint a Bearer API Token

Apple Shortcuts authenticates with a revocable Bearer token (never your browser passphrase).

1. Run the MoCi CLI on the machine hosting MoCi:
   ```bash
   python -m backend.cli create-token --label "iOS Shortcut"
   ```
   *(If running in Docker: `docker compose exec moci python -m backend.cli create-token --label "iOS Shortcut"`)*
2. Copy the printed token (shown once) and note your MoCi HTTPS base URL (e.g., `https://moci.your-tailnet.ts.net` via Tailscale Funnel or Cloudflare Tunnel).
3. You can revoke the token at any time with:
   ```bash
   python -m backend.cli revoke-token --label "iOS Shortcut"
   ```

---

## 1. iPhone & Mac Apple Shortcut (`Save to MoCi`)

Build or generate this shortcut once on macOS — **iCloud syncs it automatically** to your iPhone and iPad.

### Quickest Install (Programmatic Signed `.shortcut` on macOS)

Generate a cryptographically signed `Save to MoCi.shortcut` directly on your Mac and open it in the Shortcuts app for 1-click import:

```bash
TOKEN=$(.venv/bin/python -m backend.cli create-token --label "Apple Shortcut" | awk '/Token \(save now/{print $NF}')
.venv/bin/python scripts/build_apple_shortcut.py \
  --url "https://YOUR-MOCI-HOST" \
  --token "$TOKEN" \
  --output "/tmp/Save to MoCi.shortcut" \
  --open
```

Click **Add Shortcut** in the macOS Shortcuts window, then delete `/tmp/Save to MoCi.shortcut`. iCloud automatically syncs **Save to MoCi** to your iPhone's Share Sheet (and Mac's Services menu — optionally bind `⌘⇧M` under Shortcut Details `ⓘ`).

### Manual Setup (Shortcut Settings & Actions)

- **Name:** `Save to MoCi`
- **iPhone / iPad:** Enable **Show in Share Sheet** → Receive **Text** and **URLs**.
  - *Optional 1-tap capture for WeChat / WeChat Read / Xiaohongshu:* Bind `Save to MoCi` to your iPhone **Action Button** or **Settings → Accessibility → Touch → Back Tap (Double Tap)**. When invoked without Share Sheet text, the shortcut automatically falls back to your **Clipboard**.
- **Mac:** Enable **Use as Quick Action** → check **Services Menu** and assign keyboard shortcut **`⌘⇧M`**. Now highlighting Chinese text in Notes, PDFs, WeChat, Kindle, or any macOS app and pressing **`⌘⇧M`** saves directly to MoCi.

### Step-by-Step Actions

Create two top-level **Text** variables at the top of the shortcut so credentials live in one place:
1. **Text:** `https://YOUR-MOCI-HOST` → **Set Variable** `MOCI_URL`
2. **Text:** `YOUR_BEARER_TOKEN` → **Set Variable** `MOCI_TOKEN`

#### Step A: Read Share Sheet Input (with Clipboard Fallback)

3. **If** `Shortcut Input` *has any value*:
   - **Set Variable** `RawText` to `Shortcut Input`
4. **Otherwise**:
   - **Get Clipboard**
   - **Set Variable** `RawText` to `Clipboard`
5. **End If**
6. **If** `RawText` *does not have any value*:
   - **Show Notification** `"No Chinese text selected or copied."`
   - **Stop This Shortcut**
7. **End If**

#### Step B: Count CJK Characters (`≤ 6` = Instant Save, `> 6` = Candidate Picker)

8. **Match Text:** pattern `[\u4e00-\u9fff]` in `RawText`
9. **Count** `Items` in `Matches` → **Set Variable** `CjkCount`
10. **If** `CjkCount` *is less than or equal to* `6`:

    **Fast Path (< 5s Zero-Prompt Save):**
    - **Get Contents of URL:** `MOCI_URL/api/capture/text`
      - **Method:** `POST`
      - **Headers:**
        - `Authorization`: `Bearer MOCI_TOKEN`
        - `Content-Type`: `application/json`
      - **Request Body:** `JSON`
        - `word` (Text): `RawText`
        - `context` (Text): *(leave blank)*
        - `sourceType` (Text): `text`
        - `sourceTitle` (Text): `iOS Capture` *(or `Mac Capture`)*
    - **Get Dictionary Value** for key `notificationText` in `Contents of URL`
    - **Show Notification:** `Dictionary Value` (Title: `墨词 MoCi`)
    - **Stop This Shortcut**

11. **Otherwise** *(Sentence Selection — `CjkCount > 6`)*:

    **Sentence Path (Boilerplate Cleaning + Ranked Candidate Picker):**
    - **Get Contents of URL:** `MOCI_URL/api/capture/text`
      - **Method:** `POST`
      - **Headers:**
        - `Authorization`: `Bearer MOCI_TOKEN`
        - `Content-Type`: `application/json`
      - **Request Body:** `JSON`
        - `context` (Text): `RawText`
        - `extractCandidates` (Boolean): `true`
    - **Set Variable** `ExtractResp` to `Contents of URL`
    - **Get Dictionary Value** for `cleanedContext` in `ExtractResp` → **Set Variable** `CleanedContext`
    - **Get Dictionary Value** for `extractedTitle` in `ExtractResp` → **Set Variable** `ExtractedTitle`
    - **Get Dictionary Value** for `candidates` in `ExtractResp` → **Set Variable** `Candidates`
    - **Count** `Items` in `Candidates` → **Set Variable** `CandCount`
    - **If** `CandCount` *is greater than* `0`:
      - **Repeat with Each** `Item` in `Candidates`:
        - **Get Dictionary Value** for `word` → `W`
        - **Get Dictionary Value** for `pinyin` → `Py`
        - **Get Dictionary Value** for `gloss` → `Gl`
        - **Get Dictionary Value** for `inDeck` → `InDeck`
        - **If** `InDeck` *is true*: **Text** `W (Py) — Gl [in deck]`
        - **Otherwise**: **Text** `W (Py) — Gl`
        - **Add** result to variable `Choices`
      - **End Repeat**
      - **Add** `"Type custom word…"` to variable `Choices`
      - **Choose from List:** `Choices` (Prompt: `"Save which word(s) to MoCi?"`, **Select Multiple: On**) → **Set Variable** `Picked`
    - **Otherwise** *(no dictionary candidates found)*:
      - **Set Variable** `Picked` to `"Type custom word…"`
    - **End If**
    - **Repeat with Each** `Choice` in `Picked`:
      - **If** `Choice` *is* `"Type custom word…"`:
        - **Ask for Input** (Text, Prompt: `"Enter Chinese word to save:"`) → **Set Variable** `TargetWord`
      - **Otherwise**:
        - **Split Text** `Choice` by `Spaces` → **Get First Item** from Split Text → **Set Variable** `TargetWord`
      - **End If**
      - **Get Contents of URL:** `MOCI_URL/api/capture/text`
        - **Method:** `POST`
        - **Headers:**
          - `Authorization`: `Bearer MOCI_TOKEN`
          - `Content-Type`: `application/json`
        - **Request Body:** `JSON`
          - `word` (Text): `TargetWord`
          - `context` (Text): `CleanedContext`
          - `sourceTitle` (Text): `ExtractedTitle`
          - `sourceType` (Text): `text`
      - **Get Dictionary Value** for `notificationText` in `Contents of URL`
      - **Show Notification:** `Dictionary Value` (Title: `墨词 MoCi`)
    - **End Repeat**

12. **End If**

### Tips for Chinese Reading Apps

- **WeChat Read (`微信读书`), Kindle, Zhihu, Xiaohongshu:** Copy a quote directly (even with `「...」——摘自《三体》来自微信读书`) and invoke `Save to MoCi` via Action Button / Back Tap / Share Sheet. MoCi strips the app wrapper automatically and uses `三体` as `sourceTitle`.
- **Traditional Chinese:** Highlighting Traditional characters (e.g., `鋒利`) automatically normalizes and merges into the Simplified headword (`锋利`) while preserving `鋒利` in `matchedText`—never duplicating cards or resetting your FSRS schedule.

---

## 2. Desktop Browser Bookmarklet (Mac Safari & Chrome)

Why a popup instead of direct `fetch()`? Sites like WeChat, Zhihu, and BBC send strict `Content-Security-Policy: connect-src` headers that block cross-origin `fetch()` calls from bookmarklets. Opening MoCi's `/capture` popup works on **every** website, never mutates on `GET`, and submits using your existing MoCi browser session cookie.

> **Easiest setup:** Open your live MoCi web app → **Stats** → **Capture Toolkit** to drag or copy a bookmarklet pre-filled with your exact MoCi server URL.

### Ready-to-Use Bookmarklet

Replace `https://YOUR-MOCI-HOST` with your MoCi origin (e.g. `https://moci.your-tailnet.ts.net` or `http://127.0.0.1:8000`) and save as a bookmark in your browser's Favorites / Bookmarks Bar:

```javascript
javascript:(function(){var MOCI='https://YOUR-MOCI-HOST';var sel=window.getSelection();var word=sel?sel.toString().trim():'';var ctx='';if(sel&&sel.rangeCount>0){var node=sel.anchorNode;if(node&&node.nodeType===3)node=node.parentElement;var blocks={P:1,DIV:1,LI:1,BLOCKQUOTE:1,ARTICLE:1,TD:1,DD:1,H1:1,H2:1,H3:1,H4:1,H5:1,H6:1};var el=node;while(el&&el!==document.body&&!blocks[el.tagName])el=el.parentElement;var raw=(el?el.innerText||el.textContent||'':'').replace(/\s+/g,' ').trim();if(raw){var idx=word?raw.indexOf(word):-1;if(idx>=0){var s=idx,e=idx+word.length;var stops=/[。！？!?]/;while(s>0&&!stops.test(raw[s-1])&&idx-s<90)s--;while(e<raw.length&&!stops.test(raw[e])&&e-(idx+word.length)<90)e++;if(e<raw.length&&stops.test(raw[e]))e++;ctx=raw.slice(s,e).trim();}else{ctx=raw.slice(0,180).trim();}}if(ctx.length>180)ctx=ctx.slice(0,180).trim();}var q=new URLSearchParams({word:word,context:ctx,title:document.title||'',url:location.href||''});window.open(MOCI+'/capture?'+q.toString(),'moci_capture','width=460,height=580,noopener=no');})();
```

### How It Works

1. Highlight any Chinese word (or full sentence) on a webpage and click **Save to MoCi** in your Bookmarks Bar.
2. The bookmarklet walks up from `selection.anchorNode` to the nearest block-level element (`p`, `div`, `li`, `blockquote`, `article`, `td`, `dd`, `h1`–`h6`) so selections inside inline `<span>`, `<a>`, or `<em>` tags still capture the full enclosing sentence (trimmed around `。！？!?` to ≤ 180 chars).
3. A `460×580` MoCi `/capture` popup opens pre-filled with the word, enclosing sentence, page title, and URL.
4. Press **`Enter`** (or click **Save to MoCi**) to save and auto-close the popup. If you highlighted a full sentence instead of a single word, click **Extract Words** right inside the popup.

### Safari Popup-Permission Note

macOS Safari blocks `window.open()` popups on some sites by default. If clicking the bookmarklet does not open the MoCi popup window:
1. Open **Safari → Settings (⌘,) → Websites → Pop-up Windows**.
2. Set the reading site (or *"When visiting other websites"*) to **Allow** (or **Notify**).
3. Click the bookmarklet again — the `460×580` MoCi capture window will open cleanly.
