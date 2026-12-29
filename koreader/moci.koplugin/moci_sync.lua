--[[
MoCi Sync — KOReader network, SQLite reader, and local persistence module.

Uses authentic KOReader built-in modules:
  datastorage, luasettings, lua-ljsqlite3/init, rapidjson,
  socket.http, ssl.https, ltn12, socketutil, util, logger, libs/libkoreader-lfs
--]]

local DataStorage = require("datastorage")
local LuaSettings = require("luasettings")
local SQ3 = require("lua-ljsqlite3/init")
local rapidjson = require("rapidjson")
local http = require("socket.http")
local https = require("ssl.https")
local ltn12 = require("ltn12")
local socketutil = require("socketutil")
local util = require("util")
local logger = require("logger")
local lfs = require("libs/libkoreader-lfs")

local Core = require("moci_core")

local Sync = {}

local DEFAULT_DAILY_NEW_CAP = 15
local KOBO_WORDS_MAX_BATCH = 5000

-- ---------------------------------------------------------------------------
-- Paths & Settings (`DataStorage:getSettingsDir() .. "/moci_settings.lua"`)
-- ---------------------------------------------------------------------------

function Sync:getSettingsPath()
    return DataStorage:getSettingsDir() .. "/moci_settings.lua"
end

function Sync:getCachePath()
    return DataStorage:getSettingsDir() .. "/moci_cache.json"
end

function Sync:getPendingPath()
    return DataStorage:getSettingsDir() .. "/moci_pending_reviews.json"
end

function Sync:getVocabDbPath()
    return DataStorage:getSettingsDir() .. "/vocabulary_builder.sqlite3"
end

function Sync:getDefaultDigestDir()
    return DataStorage:getDataDir() .. "/moci_digests"
end

function Sync:openSettings()
    return LuaSettings:open(self:getSettingsPath())
end

local function normalize_url(url)
    if type(url) ~= "string" then
        return ""
    end
    local trimmed = url:gsub("^%s+", ""):gsub("%s+$", "")
    trimmed = trimmed:gsub("/+$", "")
    return trimmed
end

function Sync:getConfig()
    local s = self:openSettings()
    local server_url = normalize_url(s:readSetting("server_url", ""))
    local api_token = tostring(s:readSetting("api_token", "") or ""):gsub("^%s+", ""):gsub("%s+$", "")
    local daily_new_cap = tonumber(s:readSetting("daily_new_cap", DEFAULT_DAILY_NEW_CAP)) or DEFAULT_DAILY_NEW_CAP
    if daily_new_cap < 0 then
        daily_new_cap = 0
    end
    local digest_dir = s:readSetting("digest_dir", self:getDefaultDigestDir())
    if type(digest_dir) ~= "string" or digest_dir == "" then
        digest_dir = self:getDefaultDigestDir()
    end
    local last_etag = s:readSetting("last_etag")
    local last_sync_at = tonumber(s:readSetting("last_sync_at"))

    return {
        server_url = server_url,
        api_token = api_token,
        daily_new_cap = math.floor(daily_new_cap),
        digest_dir = digest_dir,
        last_etag = last_etag,
        last_sync_at = last_sync_at,
    }
end

function Sync:saveConfig(cfg)
    local s = self:openSettings()
    if cfg.server_url ~= nil then
        s:saveSetting("server_url", normalize_url(cfg.server_url))
    end
    if cfg.api_token ~= nil then
        local tok = tostring(cfg.api_token):gsub("^%s+", ""):gsub("%s+$", "")
        s:saveSetting("api_token", tok)
    end
    if cfg.daily_new_cap ~= nil then
        local cap = math.max(0, math.floor(tonumber(cfg.daily_new_cap) or DEFAULT_DAILY_NEW_CAP))
        s:saveSetting("daily_new_cap", cap)
    end
    if cfg.digest_dir ~= nil then
        local d = tostring(cfg.digest_dir):gsub("^%s+", ""):gsub("%s+$", "")
        if d == "" then
            d = self:getDefaultDigestDir()
        end
        s:saveSetting("digest_dir", d)
    end
    if cfg.last_etag ~= nil then
        s:saveSetting("last_etag", cfg.last_etag)
    end
    if cfg.last_sync_at ~= nil then
        s:saveSetting("last_sync_at", cfg.last_sync_at)
    end
    s:flush()
end

-- ---------------------------------------------------------------------------
-- Local JSON Persistence (Cache + Offline Pending Reviews)
-- ---------------------------------------------------------------------------

local function read_file(path)
    local f = io.open(path, "rb")
    if not f then
        return nil
    end
    local data = f:read("*a")
    f:close()
    return data
end

local function write_file_atomic(path, content)
    local tmp = path .. ".tmp"
    local f, err = io.open(tmp, "wb")
    if not f then
        return false, err
    end
    local ok, werr = f:write(content)
    f:close()
    if not ok then
        os.remove(tmp)
        return false, werr
    end
    local renamed, rerr = os.rename(tmp, path)
    if not renamed then
        os.remove(tmp)
        return false, rerr
    end
    return true
end

function Sync:loadCache()
    local raw = read_file(self:getCachePath())
    if not raw or raw == "" then
        return nil
    end
    local ok, decoded = pcall(rapidjson.decode, raw)
    if not ok or type(decoded) ~= "table" then
        logger.warn("MoCi: failed to decode moci_cache.json:", decoded)
        return nil
    end
    if type(decoded.srs) ~= "table" then
        decoded.srs = { cards = {}, reviewedToday = 0, newStudiedToday = 0 }
    end
    if type(decoded.srs.cards) ~= "table" then
        decoded.srs.cards = {}
    end
    return decoded
end

function Sync:saveCache(cache)
    local ok, encoded = pcall(rapidjson.encode, cache)
    if not ok then
        logger.warn("MoCi: failed to encode cache:", encoded)
        return false, encoded
    end
    return write_file_atomic(self:getCachePath(), encoded)
end

function Sync:loadPendingReviews()
    local raw = read_file(self:getPendingPath())
    if not raw or raw == "" then
        return {}
    end
    local ok, decoded = pcall(rapidjson.decode, raw)
    if not ok or type(decoded) ~= "table" then
        logger.warn("MoCi: failed to decode moci_pending_reviews.json:", decoded)
        return {}
    end
    return decoded
end

function Sync:savePendingReviews(pendingList)
    if type(pendingList) ~= "table" or #pendingList == 0 then
        return write_file_atomic(self:getPendingPath(), "[]")
    end
    local ok, encoded = pcall(rapidjson.encode, pendingList)
    if not ok then
        logger.warn("MoCi: failed to encode pending reviews:", encoded)
        return false, encoded
    end
    return write_file_atomic(self:getPendingPath(), encoded)
end

-- ---------------------------------------------------------------------------
-- Read-Only KOReader vocabulary_builder.sqlite3 Reader
-- ---------------------------------------------------------------------------

function Sync:readLocalKoboWords()
    local db_path = self:getVocabDbPath()
    if lfs.attributes(db_path, "mode") ~= "file" then
        return nil, "vocabulary_builder.sqlite3 not found"
    end

    local ok_open, conn = pcall(SQ3.open, db_path, "ro")
    if not ok_open or not conn then
        return nil, "Failed to open vocabulary_builder.sqlite3: " .. tostring(conn)
    end

    local rows = {}
    local ok_query, query_err = pcall(function()
        local stmt = conn:prepare([[
            SELECT v.word, t.name, v.prev_context, v.next_context,
                   v.create_time, v.review_time, v.due_time, v.review_count, v.streak_count
            FROM vocabulary AS v
            LEFT JOIN title AS t ON t.id = v.title_id
            ORDER BY v.create_time ASC
        ]])
        if not stmt then
            error("prepare returned nil")
        end
        local ok_loop, loop_err = pcall(function()
            while true do
                local row = stmt:step()
                if not row then
                    break
                end
                rows[#rows + 1] = {
                    row[1],
                    row[2],
                    row[3],
                    row[4],
                    row[5] and tonumber(row[5]) or nil,
                    row[6] and tonumber(row[6]) or nil,
                    row[7] and tonumber(row[7]) or nil,
                    row[8] and tonumber(row[8]) or 0,
                    row[9] and tonumber(row[9]) or 0,
                }
            end
        end)
        if stmt.close then
            pcall(stmt.close, stmt)
        elseif stmt.finalize then
            pcall(stmt.finalize, stmt)
        end
        if not ok_loop then
            error(loop_err)
        end
    end)

    pcall(conn.close, conn)

    if not ok_query then
        logger.warn("MoCi: SQLite read error:", query_err)
        return nil, "SQLite read error: " .. tostring(query_err)
    end

    local payload, skipped = Core.buildKoboSyncPayload(rows, KOBO_WORDS_MAX_BATCH)
    return payload, nil, skipped
end

-- ---------------------------------------------------------------------------
-- HTTP / HTTPS Transport (LuaSocket + LuaSec + socketutil)
-- ---------------------------------------------------------------------------

local function url_encode(str)
    return (tostring(str):gsub("([^%w%-_%.~])", function(c)
        return string.format("%%%02X", string.byte(c))
    end))
end

local function format_http_error(code, body)
    local detail = ""
    if type(body) == "string" and body ~= "" then
        local ok, parsed = pcall(rapidjson.decode, body)
        if ok and type(parsed) == "table" then
            if type(parsed.error) == "table" and parsed.error.message then
                detail = tostring(parsed.error.message)
            elseif parsed.detail then
                detail = tostring(parsed.detail)
            end
        end
    end
    if code == 401 then
        return "Authentication failed (401). Check your MoCi Bearer token in Settings."
    elseif code == 403 then
        return "Access forbidden (403)." .. (detail ~= "" and (" " .. detail) or "")
    elseif code == 429 then
        return "Rate limit reached (429). Please wait and try again."
    elseif type(code) == "number" then
        return string.format("Server returned HTTP %d%s", code, detail ~= "" and (": " .. detail) or "")
    else
        return "Network error: " .. tostring(code)
    end
end

local function http_request(method, url, opts)
    local o = opts or {}
    local headers = {
        ["User-Agent"] = "MoCi-KOReader/1.0",
        ["Accept"] = o.accept or "application/json",
    }
    if o.token and o.token ~= "" then
        headers["Authorization"] = "Bearer " .. o.token
    end
    if o.etag and o.etag ~= "" then
        headers["If-None-Match"] = o.etag
    end

    local source = nil
    if o.body ~= nil then
        headers["Content-Type"] = o.content_type or "application/json"
        headers["Content-Length"] = tostring(#o.body)
        source = ltn12.source.string(o.body)
    end

    local response_chunks = {}
    local sink = o.sink
    if not sink then
        if socketutil.table_sink then
            sink = socketutil.table_sink(response_chunks)
        else
            sink = ltn12.sink.table(response_chunks)
        end
    end

    local req_lib = url:match("^https://") and https or http
    local block_timeout = o.block_timeout or socketutil.LARGE_BLOCK_TIMEOUT or 15
    local total_timeout = o.total_timeout or socketutil.LARGE_TOTAL_TIMEOUT or 45

    socketutil:set_timeout(block_timeout, total_timeout)
    local ok_call, res, code, resp_headers, status_line = pcall(req_lib.request, {
        url = url,
        method = method,
        headers = headers,
        source = source,
        sink = sink,
        redirect = false,
    })
    socketutil:reset_timeout()

    if not ok_call then
        return nil, nil, nil, "Request error: " .. tostring(res)
    end
    if not res then
        return nil, code, resp_headers, format_http_error(code, nil)
    end

    local body_str = o.sink and "" or table.concat(response_chunks)
    return tonumber(code) or code, body_str, resp_headers or {}, status_line
end

local function get_header(headers, name_lower)
    if type(headers) ~= "table" then
        return nil
    end
    if headers[name_lower] ~= nil then
        return headers[name_lower]
    end
    for k, v in pairs(headers) do
        if type(k) == "string" and k:lower() == name_lower then
            return v
        end
    end
    return nil
end

-- ---------------------------------------------------------------------------
-- Full 2-Way Sync Workflow
-- ---------------------------------------------------------------------------

function Sync:syncAll()
    local cfg = self:getConfig()
    if cfg.server_url == "" then
        return false, "MoCi server URL is not configured. Open MoCi -> Settings first."
    end

    local base = cfg.server_url
    local token = cfg.api_token
    local cache = self:loadCache()
    local words_added = 0
    local contexts_added = 0
    local kobo_push_note = nil

    -- 1. Push local KOReader vocabulary_builder.sqlite3 words (read-only!)
    local kobo_payload, db_err = self:readLocalKoboWords()
    if kobo_payload and kobo_payload.words and #kobo_payload.words > 0 then
        local body_json = rapidjson.encode(kobo_payload)
        local code, body, _, err = http_request("POST", base .. "/api/sync/kobo-words", {
            token = token,
            body = body_json,
        })
        if not code then
            return false, "Sync failed while uploading Kobo words: " .. tostring(err)
        end
        if code ~= 200 then
            return false, "Kobo words upload failed: " .. format_http_error(code, body)
        end
        local ok_dec, data = pcall(rapidjson.decode, body)
        if ok_dec and type(data) == "table" then
            words_added = tonumber(data.wordsAdded) or 0
            contexts_added = tonumber(data.contextsAdded) or 0
        end
    elseif db_err then
        logger.dbg("MoCi: skipping Kobo DB push:", db_err)
        kobo_push_note = "no local vocab DB"
    end

    -- 2. Flush queued offline FSRS reviews (idempotent via clientReviewId)
    local pending = self:loadPendingReviews()
    local acked_ids = {}
    local reviews_uploaded = 0
    local review_error = nil

    for i = 1, #pending do
        local item = pending[i]
        if item and item.wordId and item.rating then
            local req_body = rapidjson.encode({
                clientReviewId = item.clientReviewId,
                wordId = item.wordId,
                rating = item.rating,
                clientReviewedAt = item.clientReviewedAt,
                surface = item.surface or "kobo",
            })
            local code, body, _, err = http_request("POST", base .. "/api/srs/review", {
                token = token,
                body = req_body,
            })
            if not code then
                review_error = tostring(err)
                break
            elseif code == 200 then
                acked_ids[item.clientReviewId] = true
                reviews_uploaded = reviews_uploaded + 1
            elseif code == 404 then
                -- Word no longer exists / archived on server; drop so queue does not wedge
                logger.warn("MoCi: dropping pending review for missing word:", item.wordId)
                acked_ids[item.clientReviewId] = true
            else
                review_error = format_http_error(code, body)
                break
            end
        end
    end

    local remaining_pending = Core.reconcilePendingAcks(pending, acked_ids)
    self:savePendingReviews(remaining_pending)

    if review_error then
        return false, string.format(
            "Uploaded %d/%d reviews before error: %s",
            reviews_uploaded,
            #pending,
            review_error
        )
    end

    -- 3. Pull GET /api/dataset (with ETag / 304 support if cache already has dataset)
    local send_etag = (cache and type(cache.dataset) == "table") and cfg.last_etag or nil
    local ds_code, ds_body, ds_headers, ds_err = http_request("GET", base .. "/api/dataset", {
        token = token,
        etag = send_etag,
    })
    if not ds_code then
        return false, "Failed to fetch dataset: " .. tostring(ds_err)
    end

    local dataset = cache and cache.dataset or nil
    local new_etag = cfg.last_etag

    if ds_code == 304 then
        -- Dataset unchanged; keep cached copy
        local hdr_etag = get_header(ds_headers, "etag")
        if hdr_etag and hdr_etag ~= "" then
            new_etag = hdr_etag
        end
    elseif ds_code == 200 then
        local ok_ds, decoded_ds = pcall(rapidjson.decode, ds_body)
        if not ok_ds or type(decoded_ds) ~= "table" then
            return false, "Invalid JSON received from /api/dataset."
        end
        dataset = decoded_ds
        local hdr_etag = get_header(ds_headers, "etag")
        if hdr_etag and hdr_etag ~= "" then
            new_etag = hdr_etag
        end
    else
        return false, "Failed to fetch dataset: " .. format_http_error(ds_code, ds_body)
    end

    -- 4. Pull GET /api/srs
    local srs_code, srs_body, _, srs_err = http_request("GET", base .. "/api/srs", {
        token = token,
    })
    if not srs_code then
        return false, "Failed to fetch SRS state: " .. tostring(srs_err)
    end
    if srs_code ~= 200 then
        return false, "Failed to fetch SRS state: " .. format_http_error(srs_code, srs_body)
    end

    local ok_srs, decoded_srs = pcall(rapidjson.decode, srs_body)
    if not ok_srs or type(decoded_srs) ~= "table" then
        return false, "Invalid JSON received from /api/srs."
    end

    local merged_cards = Core.mergeServerSrs(decoded_srs.cards or {}, remaining_pending)
    local now_sec = os.time()

    local new_cache = {
        dataset = dataset,
        srs = {
            cards = merged_cards,
            serverTime = tonumber(decoded_srs.serverTime) or (now_sec * 1000),
            reviewedToday = tonumber(decoded_srs.reviewedToday) or 0,
            newStudiedToday = tonumber(decoded_srs.newStudiedToday) or 0,
        },
        cachedAt = now_sec,
    }

    local saved_ok, save_err = self:saveCache(new_cache)
    if not saved_ok then
        return false, "Synced from server, but failed to save local cache: " .. tostring(save_err)
    end

    self:saveConfig({
        last_etag = new_etag,
        last_sync_at = now_sec,
    })

    local total_words = (type(dataset) == "table" and type(dataset.words) == "table") and #dataset.words or 0
    local parts = {}
    if kobo_push_note then
        parts[#parts + 1] = kobo_push_note
    else
        parts[#parts + 1] = string.format("+%d Kobo words", words_added)
        if contexts_added > words_added then
            parts[#parts + 1] = string.format("+%d contexts", contexts_added)
        end
    end
    parts[#parts + 1] = string.format("%d reviews uploaded", reviews_uploaded)
    parts[#parts + 1] = string.format("%d total words", total_words)

    local summary = "Synced! " .. table.concat(parts, " · ")
    return true, summary, {
        wordsAdded = words_added,
        contextsAdded = contexts_added,
        reviewsUploaded = reviews_uploaded,
        totalWords = total_words,
    }
end

-- ---------------------------------------------------------------------------
-- Study Digest EPUB Download (`GET /api/digest.epub`)
-- ---------------------------------------------------------------------------

local function parse_content_disposition_filename(header_val)
    if type(header_val) ~= "string" then
        return nil
    end
    local fn = header_val:match('filename="([^"]+)"')
        or header_val:match("filename=([^;%s]+)")
    if not fn then
        return nil
    end
    -- Sanitize to basename only
    fn = fn:gsub(".*[/\\]", "")
    fn = fn:gsub("[^%w%._%-]", "_")
    if fn == "" or fn == "." or fn == ".." then
        return nil
    end
    if not fn:lower():match("%.epub$") then
        fn = fn .. ".epub"
    end
    return fn
end

function Sync:downloadDigestEpub(opts)
    local cfg = self:getConfig()
    if cfg.server_url == "" then
        return false, "MoCi server URL is not configured. Open MoCi -> Settings first."
    end

    local o = opts or {}
    local scope = o.scope or "due_and_next"
    local limit = tonumber(o.limit) or 25
    if limit < 1 then
        limit = 1
    elseif limit > 100 then
        limit = 100
    end

    local query = {
        "scope=" .. url_encode(scope),
        "limit=" .. tostring(math.floor(limit)),
    }
    if o.tier ~= nil then
        query[#query + 1] = "tier=" .. tostring(math.floor(tonumber(o.tier)))
    end
    if type(o.clusterId) == "string" and o.clusterId ~= "" then
        query[#query + 1] = "clusterId=" .. url_encode(o.clusterId)
    end

    local url = cfg.server_url .. "/api/digest.epub?" .. table.concat(query, "&")
    local digest_dir = cfg.digest_dir
    local ok_dir, dir_err = util.makePath(digest_dir)
    if not ok_dir then
        return false, "Could not create digest folder: " .. tostring(dir_err)
    end

    local tmp_path = digest_dir .. "/.moci-digest-download.tmp"
    local f, ferr = io.open(tmp_path, "wb")
    if not f then
        return false, "Could not open temp file for EPUB download: " .. tostring(ferr)
    end

    local file_sink = socketutil.file_sink and socketutil.file_sink(f) or ltn12.sink.file(f)
    local code, _, resp_headers, err = http_request("GET", url, {
        token = cfg.api_token,
        accept = "application/epub+zip, */*",
        sink = file_sink,
        block_timeout = socketutil.LARGE_BLOCK_TIMEOUT or 20,
        total_timeout = socketutil.LARGE_TOTAL_TIMEOUT or 60,
    })

    -- ltn12.sink.file closes `f` on completion; ensure closed if error occurred early
    pcall(function() f:close() end)

    if not code then
        os.remove(tmp_path)
        return false, "EPUB download failed: " .. tostring(err)
    end
    if code ~= 200 then
        local err_body = read_file(tmp_path)
        os.remove(tmp_path)
        return false, "EPUB download failed: " .. format_http_error(code, err_body)
    end

    -- Verify ZIP/EPUB magic header ("PK")
    local check = io.open(tmp_path, "rb")
    local magic = check and check:read(2) or ""
    if check then
        check:close()
    end
    if magic ~= "PK" then
        os.remove(tmp_path)
        return false, "Downloaded file was not a valid EPUB archive."
    end

    local cd = get_header(resp_headers, "content-disposition")
    local filename = parse_content_disposition_filename(cd)
        or string.format("moci-digest-%s.epub", os.date("%Y-%m-%d"))
    if o.clusterId and o.clusterId ~= "" and not cd then
        filename = string.format("moci-digest-%s-%s.epub", o.clusterId:gsub("[^%w%-_]", ""), os.date("%Y-%m-%d"))
    end

    local final_path = digest_dir .. "/" .. filename
    os.remove(final_path)
    local ok_ren, ren_err = os.rename(tmp_path, final_path)
    if not ok_ren then
        os.remove(tmp_path)
        return false, "Could not save EPUB to " .. final_path .. ": " .. tostring(ren_err)
    end

    return true, final_path, filename
end

return Sync
