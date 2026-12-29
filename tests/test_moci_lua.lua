#!/usr/bin/env lua
--[[
Standalone Lua 5.1 / LuaJIT test suite for MoCi KOReader plugin (`koreader/moci.koplugin`).

Run from repo root:
  luajit tests/test_moci_lua.lua
  # or
  lua tests/test_moci_lua.lua

Zero external Lua dependencies required (includes a minimal pure-Lua JSON decoder
fallback for loading `tests/fsrs_golden_vectors.json`).
--]]

-- Resolve repo root relative to this script or current working directory
local script_path = (arg and arg[0]) or "tests/test_moci_lua.lua"
local repo_root = script_path:match("^(.*)[/\\]tests[/\\]test_moci_lua%.lua$")
if not repo_root or repo_root == "" then
    repo_root = "."
end

package.path = repo_root .. "/koreader/moci.koplugin/?.lua;" .. package.path

local Core = require("moci_core")

-- ---------------------------------------------------------------------------
-- Tiny Test Harness
-- ---------------------------------------------------------------------------

local passed = 0
local failed = 0

local function assert_eq(actual, expected, label)
    if actual ~= expected then
        error(string.format("%s: expected %s (%s), got %s (%s)",
            label, tostring(expected), type(expected), tostring(actual), type(actual)), 2)
    end
end

local function assert_true(cond, label)
    if not cond then
        error(string.format("%s: expected truthy, got %s", label, tostring(cond)), 2)
    end
end

local function assert_contains(haystack, needle, label)
    if type(haystack) ~= "string" or not string.find(haystack, needle, 1, true) then
        error(string.format("%s: expected string containing %q, got:\n%s",
            label, tostring(needle), tostring(haystack)), 2)
    end
end

local function run_test(name, fn)
    local ok, err = pcall(fn)
    if ok then
        passed = passed + 1
        print(string.format("[PASS] %s", name))
    else
        failed = failed + 1
        print(string.format("[FAIL] %s -> %s", name, tostring(err)))
    end
end

-- ---------------------------------------------------------------------------
-- Minimal Pure-Lua JSON Decoder (for standalone execution without rapidjson)
-- ---------------------------------------------------------------------------

local json_decode
do
    local ok_rj, rj = pcall(require, "rapidjson")
    if ok_rj and type(rj) == "table" and type(rj.decode) == "function" then
        json_decode = rj.decode
    else
        local function skip_ws(s, i)
            local _, j = s:find("^[ \t\r\n]*", i)
            return (j or (i - 1)) + 1
        end

        local parse_value

        local function parse_string(s, i)
            i = i + 1 -- skip opening quote
            local out = {}
            while i <= #s do
                local c = s:sub(i, i)
                if c == '"' then
                    return table.concat(out), i + 1
                elseif c == "\\" then
                    local esc = s:sub(i + 1, i + 1)
                    if esc == '"' or esc == "\\" or esc == "/" then
                        out[#out + 1] = esc
                        i = i + 2
                    elseif esc == "n" then
                        out[#out + 1] = "\n"
                        i = i + 2
                    elseif esc == "r" then
                        out[#out + 1] = "\r"
                        i = i + 2
                    elseif esc == "t" then
                        out[#out + 1] = "\t"
                        i = i + 2
                    elseif esc == "b" then
                        out[#out + 1] = "\b"
                        i = i + 2
                    elseif esc == "f" then
                        out[#out + 1] = "\f"
                        i = i + 2
                    elseif esc == "u" then
                        local hex = s:sub(i + 2, i + 5)
                        local cp = tonumber(hex, 16)
                        if cp < 128 then
                            out[#out + 1] = string.char(cp)
                        elseif cp < 2048 then
                            out[#out + 1] = string.char(
                                192 + math.floor(cp / 64),
                                128 + (cp % 64)
                            )
                        else
                            out[#out + 1] = string.char(
                                224 + math.floor(cp / 4096),
                                128 + (math.floor(cp / 64) % 64),
                                128 + (cp % 64)
                            )
                        end
                        i = i + 6
                    else
                        error("Invalid escape \\" .. tostring(esc))
                    end
                else
                    out[#out + 1] = c
                    i = i + 1
                end
            end
            error("Unterminated JSON string")
        end

        local function parse_number(s, i)
            local num_str = s:match("^%-?%d+%.?%d*[eE]?[%+%-]?%d*", i)
            if not num_str then
                error("Invalid number at " .. tostring(i))
            end
            return tonumber(num_str), i + #num_str
        end

        local function parse_array(s, i)
            i = skip_ws(s, i + 1)
            local arr = {}
            if s:sub(i, i) == "]" then
                return arr, i + 1
            end
            while true do
                local val
                val, i = parse_value(s, i)
                arr[#arr + 1] = val
                i = skip_ws(s, i)
                local ch = s:sub(i, i)
                if ch == "]" then
                    return arr, i + 1
                elseif ch == "," then
                    i = skip_ws(s, i + 1)
                else
                    error("Expected ',' or ']' at " .. tostring(i))
                end
            end
        end

        local function parse_object(s, i)
            i = skip_ws(s, i + 1)
            local obj = {}
            if s:sub(i, i) == "}" then
                return obj, i + 1
            end
            while true do
                local key
                key, i = parse_string(s, i)
                i = skip_ws(s, i)
                if s:sub(i, i) ~= ":" then
                    error("Expected ':' at " .. tostring(i))
                end
                local val
                val, i = parse_value(s, skip_ws(s, i + 1))
                obj[key] = val
                i = skip_ws(s, i)
                local ch = s:sub(i, i)
                if ch == "}" then
                    return obj, i + 1
                elseif ch == "," then
                    i = skip_ws(s, i + 1)
                else
                    error("Expected ',' or '}' at " .. tostring(i))
                end
            end
        end

        parse_value = function(s, i)
            i = skip_ws(s, i)
            local c = s:sub(i, i)
            if c == '"' then
                return parse_string(s, i)
            elseif c == "{" then
                return parse_object(s, i)
            elseif c == "[" then
                return parse_array(s, i)
            elseif s:sub(i, i + 3) == "true" then
                return true, i + 4
            elseif s:sub(i, i + 4) == "false" then
                return false, i + 5
            elseif s:sub(i, i + 3) == "null" then
                return nil, i + 4
            else
                return parse_number(s, i)
            end
        end

        json_decode = function(str)
            local val = parse_value(str, 1)
            return val
        end
    end
end

-- ---------------------------------------------------------------------------
-- 1. Syntax Validation of ALL files in koreader/moci.koplugin/
-- ---------------------------------------------------------------------------

local plugin_files = {
    "_meta.lua",
    "moci_core.lua",
    "moci_sync.lua",
    "moci_study.lua",
    "moci_clusters.lua",
    "main.lua",
}

for i = 1, #plugin_files do
    local fname = plugin_files[i]
    run_test("syntax_check:" .. fname, function()
        local full_path = repo_root .. "/koreader/moci.koplugin/" .. fname
        local chunk, err = loadfile(full_path)
        assert_true(chunk ~= nil, "loadfile(" .. full_path .. ") failed: " .. tostring(err))
    end)
end

-- ---------------------------------------------------------------------------
-- 2. FSRS Golden Vectors Parity (37/37 identical)
-- ---------------------------------------------------------------------------

run_test("fsrs_golden_vectors_37_of_37", function()
    local vec_path = repo_root .. "/tests/fsrs_golden_vectors.json"
    local f, err = io.open(vec_path, "rb")
    assert_true(f ~= nil, "open golden vectors: " .. tostring(err))
    local raw = f:read("*a")
    f:close()

    local data = json_decode(raw)
    assert_true(type(data) == "table" and type(data.vectors) == "table", "parsed vectors")
    assert_eq(#data.vectors, 37, "vector count")

    for idx = 1, #data.vectors do
        local v = data.vectors[idx]
        local got = Core.computeNextReview(v.wordId, v.prev, v.rating, v.now)
        local exp = v.expected
        local pfx = string.format("vector[%d:%s]", idx, tostring(v.name))
        assert_eq(got.id, exp.id, pfx .. ".id")
        assert_eq(got.status, exp.status, pfx .. ".status")
        assert_eq(got.reps, exp.reps, pfx .. ".reps")
        assert_eq(got.lapses, exp.lapses, pfx .. ".lapses")
        assert_eq(got.stability, exp.stability, pfx .. ".stability")
        assert_eq(got.difficulty, exp.difficulty, pfx .. ".difficulty")
        assert_eq(got.intervalDays, exp.intervalDays, pfx .. ".intervalDays")
        assert_eq(got.dueAt, exp.dueAt, pfx .. ".dueAt")
        assert_eq(got.lastReviewedAt, exp.lastReviewedAt, pfx .. ".lastReviewedAt")
    end
end)

run_test("format_interval_and_preview", function()
    assert_eq(Core.formatInterval(0.007), "10m", "10m")
    assert_eq(Core.formatInterval(0.5), "12h", "12h")
    assert_eq(Core.formatInterval(1.5), "2d", "2d")
    assert_eq(Core.formatInterval(45), "1.5mo", "1.5mo")
    assert_eq(Core.formatInterval(60), "2mo", "2mo")
    assert_eq(Core.formatInterval(365), "1y", "1y")

    local p = Core.previewIntervals("透过", nil, 1766894400000)
    assert_eq(p.again, "10m", "preview.again")
    assert_eq(p.hard, "12h", "preview.hard")
    assert_eq(p.good, "2d", "preview.good")
    assert_eq(p.easy, "4d", "preview.easy")
end)

-- ---------------------------------------------------------------------------
-- 3. Study Queue, Scope Filters, Daily New Cap & Anti-Interference Spacing
-- ---------------------------------------------------------------------------

local sample_dataset = {
    tiers = {
        { tier = 1, label = "Core Everyday", zhLabel = "核心高频" },
        { tier = 2, label = "High-Value Fluency", zhLabel = "进阶实用" },
    },
    semanticClusters = {
        {
            id = "vision",
            name = "Vision & Perspective",
            zhName = "视角与观察",
            summary = "Words for seeing, looking down, and perceiving clearly.",
            avgPriority = 82.5,
            words = { "俯瞰", "鸟瞰", "透过" },
            contrastGuides = {
                {
                    words = { "俯瞰", "鸟瞰" },
                    note = "俯瞰 emphasizes looking down physically or figuratively; 鸟瞰 is specifically a bird's-eye overview.",
                },
            },
        },
        {
            id = "cognition",
            name = "Thought & Focus",
            zhName = "思考与专注",
            summary = "Mental deliberation words.",
            avgPriority = 75.0,
            words = { "沉思", "嫉妒" },
            contrastGuides = {},
        },
    },
    words = {
        {
            id = "俯瞰",
            word = "俯瞰",
            pinyin = "fǔ kàn",
            syllables = { { text = "fǔ", tone = 3 }, { text = "kàn", tone = 4 } },
            pos = "v.",
            hsk = 6,
            priorityTier = 1,
            priorityScore = 88.0,
            priorityRank = 1,
            studyOrder = 1,
            clusterId = "vision",
            contrastWords = { "鸟瞰" },
            contrastNote = "More common than 鸟瞰 in everyday prose.",
            morphemes = { "瞰" },
            allSharedMorphemes = { "瞰" },
            morphemePeers = { "鸟瞰" },
            book = "三体",
            context = { prev = "站在山顶", next = "整座城市。", full = "站在山顶俯瞰整座城市。" },
            meaning = "to look down at; to overlook",
            contextMeaning = "Overlooking the entire city from a high vantage point.",
            usageNote = "Often takes a place noun as direct object: 俯瞰全城.",
            dictionary = {
                exactMatch = true,
                entries = {
                    {
                        headword = "俯瞰",
                        traditional = nil,
                        pinyin = "fǔ kàn",
                        definitions = { "to look down at", "to overlook" },
                        classifiers = {},
                    },
                },
            },
        },
        {
            id = "鸟瞰",
            word = "鸟瞰",
            pinyin = "niǎo kàn",
            syllables = { { text = "niǎo", tone = 3 }, { text = "kàn", tone = 4 } },
            pos = "v.",
            hsk = 6,
            priorityTier = 1,
            priorityScore = 84.0,
            priorityRank = 2,
            studyOrder = 2,
            clusterId = "vision",
            contrastWords = { "俯瞰" },
            morphemes = { "瞰" },
            allSharedMorphemes = { "瞰" },
            morphemePeers = { "俯瞰" },
            book = "三体",
            context = { prev = "从飞机上", next = "大地。", full = "从飞机上鸟瞰大地。" },
            meaning = "bird's-eye view",
        },
        {
            id = "透过",
            word = "透过",
            pinyin = "tòu guò",
            syllables = { { text = "tòu", tone = 4 }, { text = "guò", tone = 4 } },
            pos = "prep./v.",
            hsk = 5,
            priorityTier = 1,
            priorityScore = 91.0,
            priorityRank = 3,
            studyOrder = 3,
            clusterId = "vision",
            contrastWords = {},
            morphemes = { "透" },
            allSharedMorphemes = { "透" },
            morphemePeers = { "透明" },
            book = "时光尽头",
            context = { prev = "阳光", next = "玻璃照进来。", full = "阳光透过玻璃照进来。" },
            meaning = "through; via",
            contextMeaning = "Passing physically through a medium (sunlight through glass).",
            usageNote = "Pair with 玻璃/现象 to express 'through/via'.",
            dictionary = {
                exactMatch = true,
                entries = {
                    {
                        headword = "透过",
                        traditional = "透過",
                        pinyin = "tòu guò",
                        definitions = { "through", "via" },
                        classifiers = { "层 (céng)" },
                    },
                },
            },
        },
        {
            id = "沉思",
            word = "沉思",
            pinyin = "chén sī",
            syllables = { { text = "chén", tone = 2 }, { text = "sī", tone = 1 } },
            pos = "v.",
            hsk = 5,
            priorityTier = 2,
            priorityScore = 76.0,
            priorityRank = 4,
            studyOrder = 4,
            clusterId = "cognition",
            contrastWords = {},
            morphemes = {},
            allSharedMorphemes = {},
            morphemePeers = {},
            book = "时光尽头",
            context = { prev = "他望着海面", next = "着。", full = "他望着海面沉思着。" },
            meaning = "to ponder deeply",
        },
        {
            id = "嫉妒",
            word = "嫉妒",
            pinyin = "jí dù",
            syllables = { { text = "jí", tone = 2 }, { text = "dù", tone = 4 } },
            pos = "v./n.",
            hsk = 5,
            priorityTier = 2,
            priorityScore = 72.0,
            priorityRank = 5,
            studyOrder = 5,
            clusterId = "cognition",
            contrastWords = {},
            morphemes = {},
            allSharedMorphemes = {},
            morphemePeers = {},
            book = "时光尽头",
            context = { prev = "“", next = "是一种有害情绪。”", full = "“嫉妒是一种有害情绪。”" },
            meaning = "to be jealous of",
        },
    },
}

run_test("queue_anti_interference_and_due_first", function()
    local now = 1766894400000
    -- Make 嫉妒 due in the past so it MUST appear first despite studyOrder=5
    local srs = {
        ["嫉妒"] = {
            id = "嫉妒",
            status = "review",
            reps = 1,
            lapses = 0,
            stability = 1.5,
            difficulty = 5.0,
            intervalDays = 1.5,
            dueAt = now - 60000,
            lastReviewedAt = now - Core.DAY_MS,
        },
    }

    local q = Core.buildStudyQueue(sample_dataset, srs, { type = "recommended" }, {
        now = now,
        dailyNewCap = 0,
    })

    assert_eq(#q.dueWords, 1, "due count")
    assert_eq(q.queue[1].id, "嫉妒", "due word comes first")

    -- Among new words: studyOrder is 俯瞰(1), 鸟瞰(2), 透过(3), 沉思(4).
    -- Because 俯瞰 & 鸟瞰 conflict, anti-interference MUST push 鸟瞰 after 透过 & 沉思!
    assert_eq(q.newWords[1].id, "俯瞰", "first new word is studyOrder 1")
    assert_eq(q.newWords[2].id, "透过", "conflict 鸟瞰 deferred after 透过")
    assert_eq(q.newWords[3].id, "沉思", "conflict 鸟瞰 deferred after 沉思")
    assert_eq(q.newWords[4].id, "鸟瞰", "鸟瞰 placed at slot 4")
end)

run_test("queue_scopes_and_daily_new_cap", function()
    local now = 1766894400000
    local q_tier1 = Core.buildStudyQueue(sample_dataset, {}, { type = "tier", tier = 1 }, {
        now = now,
        dailyNewCap = 2,
        newStudiedToday = 1,
    })
    assert_eq(q_tier1.totalInScope, 3, "tier 1 total")
    assert_eq(q_tier1.remainingNewBudget, 1, "remaining budget = 2 - 1")
    assert_eq(#q_tier1.cappedNewWords, 1, "capped new words")
    assert_eq(q_tier1.newCapReached, false, "not reached yet")

    local q_capped = Core.buildStudyQueue(sample_dataset, {}, { type = "tier", tier = 1 }, {
        now = now,
        dailyNewCap = 2,
        newStudiedToday = 2,
    })
    assert_eq(#q_capped.queue, 0, "empty queue when cap reached")
    assert_eq(q_capped.newCapReached, true, "cap reached flag")

    local q_sem = Core.buildStudyQueue(sample_dataset, {}, { type = "semantic", clusterId = "vision" }, { now = now })
    assert_eq(q_sem.totalInScope, 3, "semantic cluster count")
    assert_contains(q_sem.scopeLabel, "视角与观察", "semantic label")

    local q_morph = Core.buildStudyQueue(sample_dataset, {}, { type = "morpheme", char = "瞰" }, { now = now })
    assert_eq(q_morph.totalInScope, 2, "morpheme family count")
end)

-- ---------------------------------------------------------------------------
-- 4. Offline Pending Queue, Optimistic SRS & 1-Step Undo
-- ---------------------------------------------------------------------------

run_test("offline_pending_queue_undo_and_reconcile", function()
    local srs = {}
    local pending = {}
    local undo_stack = {}
    local t0 = 1766894400000

    -- Review 1: new word -> good
    local r1 = Core.recordLocalReview(srs, pending, undo_stack, "透过", "good", t0, 1)
    assert_eq(srs["透过"].status, "review", "optimistic status")
    assert_eq(#pending, 1, "1 pending review")
    assert_eq(pending[1].surface, "kobo", "surface is kobo")
    assert_true(r1.pendingItem.clientReviewId:match("^kobo%-") ~= nil, "clientReviewId prefix")

    -- Review 2: second word -> hard
    local r2 = Core.recordLocalReview(srs, pending, undo_stack, "沉思", "hard", t0 + 1000, 2)
    assert_eq(#pending, 2, "2 pending reviews")

    -- Undo Review 2 while still offline -> removes from pending & restores to nil (new)
    local u2 = Core.undoLastReview(srs, pending, undo_stack)
    assert_eq(u2.wordId, "沉思", "undid 沉思")
    assert_eq(srs["沉思"], nil, "restored 沉思 to new")
    assert_eq(u2.removedFromPending, true, "cancelled unsynced pending review")
    assert_eq(u2.needsServerUndo, false, "no server undo needed")
    assert_eq(#pending, 1, "pending back to 1")

    -- Reconcile ack for r1
    local remaining = Core.reconcilePendingAcks(pending, { [r1.pendingItem.clientReviewId] = true })
    assert_eq(#remaining, 0, "acked item removed")

    -- Undo r1 after it was already flushed from pending -> needsServerUndo = true
    local u1 = Core.undoLastReview(srs, remaining, undo_stack)
    assert_eq(u1.wordId, "透过", "undid 透过")
    assert_eq(u1.removedFromPending, false, "was already synced")
    assert_eq(u1.needsServerUndo, true, "flags needsServerUndo")

    -- Test mergeServerSrs replays unsynced reviews cleanly
    local merged = Core.mergeServerSrs({}, {
        { clientReviewId = "kobo-1", wordId = "透过", rating = "easy", clientReviewedAt = t0, surface = "kobo" },
    })
    assert_eq(merged["透过"].stability, 4.0, "replayed easy stability")
end)

-- ---------------------------------------------------------------------------
-- 5. E-Ink Card & Cluster Formatters
-- ---------------------------------------------------------------------------

run_test("card_formatter_front_back_and_cluster", function()
    local w = sample_dataset.words[3] -- 透过
    assert_eq(Core.formatPinyinWithTones(w), "tòu4 guò4", "numbered tones")
    assert_eq(Core.formatPinyinWithTones(w, true), "tòu⁴ guò⁴", "superscript tones")

    -- Neutral tone 5 should omit digit
    local neutral_w = { syllables = { { text = "dōng", tone = 1 }, { text = "xi", tone = 5 } } }
    assert_eq(Core.formatPinyinWithTones(neutral_w), "dōng1 xi", "neutral tone omits 5")

    local front_no_py = Core.formatCardFront(w, {
        showPinyin = false,
        cardIndex = 1,
        queueTotal = 5,
        dueCount = 1,
        newCount = 4,
    })
    assert_contains(front_no_py, "透过", "front headword")
    assert_contains(front_no_py, "阳光【透过】玻璃照进来。", "front highlighted context")
    assert_contains(front_no_py, "《时光尽头》", "front book")
    assert_true(not string.find(front_no_py, "tòu4", 1, true), "front hides pinyin by default")

    local front_py = Core.formatCardFront(w, { showPinyin = true })
    assert_contains(front_py, "Pinyin: tòu4 guò4", "front pinyin hint")

    local back = Core.formatCardBack(w, { dataset = sample_dataset })
    assert_contains(back, "透过  (繁: 透過)", "back traditional form")
    assert_contains(back, "tòu4 guò4", "back tone-numbered pinyin")
    assert_contains(back, "■ Contextual Explanation", "LLM section")
    assert_contains(back, "Usage:", "usage note")
    assert_contains(back, "■ Dictionary (CC-CEDICT)", "CC-CEDICT section")
    assert_contains(back, "Measure words (CL): 层 (céng)", "classifiers")
    assert_contains(back, "Shared morphemes: 透 → 透明", "shared morphemes")
    assert_contains(back, "Cluster: 视角与观察 · Vision & Perspective", "cluster name")
    assert_contains(back, "Siblings: 俯瞰 · 鸟瞰", "cluster siblings")

    local cdetail = Core.formatClusterDetail(sample_dataset.semanticClusters[1], sample_dataset, {})
    assert_contains(cdetail, "■ Contrast Guides", "cluster contrast guides")
    assert_contains(cdetail, "俯瞰 vs 鸟瞰", "contrast pair")
end)

-- ---------------------------------------------------------------------------
-- 6. KOReader SQLite Row Mapping -> POST /api/sync/kobo-words
-- ---------------------------------------------------------------------------

run_test("sqlite_row_mapping_and_payload_builder", function()
    -- Positional array (matches ljsqlite3 stmt:step())
    local pos_row = {
        "透明",
        "三体",
        "玻璃非常",
        "，能看清外面。",
        1710000000,
        1710086400,
        1710172800,
        2,
        1,
    }
    local mapped = Core.mapKoboSqliteRow(pos_row)
    assert_eq(mapped.word, "透明", "word")
    assert_eq(mapped.book, "三体", "book")
    assert_eq(mapped.prevContext, "玻璃非常", "prevContext")
    assert_eq(mapped.nextContext, "，能看清外面。", "nextContext")
    assert_eq(mapped.createTime, 1710000000, "createTime")
    assert_eq(mapped.reviewTime, 1710086400, "reviewTime")
    assert_eq(mapped.dueTime, 1710172800, "dueTime")
    assert_eq(mapped.reviewCount, 2, "reviewCount")
    assert_eq(mapped.streakCount, 1, "streakCount")

    -- Row with nil optional fields
    local minimal = Core.mapKoboSqliteRow({ "嫉妒", nil, "", nil, 1791613912, nil, 1791688961, 0, 0 })
    assert_eq(minimal.word, "嫉妒", "minimal word")
    assert_eq(minimal.book, nil, "nil book omitted")
    assert_eq(minimal.prevContext, nil, "empty prev omitted")
    assert_eq(minimal.reviewTime, nil, "nil reviewTime omitted")

    -- Payload builder skips empty rows and respects maxItems cap
    local payload, skipped = Core.buildKoboSyncPayload({
        pos_row,
        { "   ", "Book" },
        minimal,
    }, 1)
    assert_eq(#payload.words, 1, "capped at 1")
    assert_eq(skipped, 2, "1 blank + 1 over cap skipped")
end)

-- ---------------------------------------------------------------------------
-- 7. Mock-KOReader Runtime Smoke Tests (all 6 plugin files executed!)
-- ---------------------------------------------------------------------------

run_test("mock_koreader_plugin_lifecycle_and_sync", function()
    -- Minimal JSON encoder for mock rapidjson
    local function json_encode(v)
        local t = type(v)
        if v == nil then
            return "null"
        elseif t == "boolean" then
            return v and "true" or "false"
        elseif t == "number" then
            if v == math.floor(v) then
                return string.format("%.0f", v)
            end
            return tostring(v)
        elseif t == "string" then
            return string.format("%q", v):gsub("\\\n", "\\n")
        elseif t == "table" then
            local n = #v
            local is_arr = n > 0
            if is_arr then
                for k in pairs(v) do
                    if type(k) ~= "number" or k < 1 or k > n or k ~= math.floor(k) then
                        is_arr = false
                        break
                    end
                end
            end
            local parts = {}
            if is_arr then
                for i = 1, n do
                    parts[#parts + 1] = json_encode(v[i])
                end
                return "[" .. table.concat(parts, ",") .. "]"
            else
                for k, val in pairs(v) do
                    parts[#parts + 1] = json_encode(tostring(k)) .. ":" .. json_encode(val)
                end
                return "{" .. table.concat(parts, ",") .. "}"
            end
        end
        return "null"
    end

    local tmp_dir = "/tmp/moci_lua_test_" .. tostring(os.time())
    local store_files = {}
    local settings_store = {
        server_url = "https://moci.example.test",
        api_token = "tok-secret-123",
        daily_new_cap = 15,
        digest_dir = tmp_dir,
    }
    local registered_actions = {}
    local shown_widgets = {}
    local http_calls = {}

    package.preload["gettext"] = function()
        return function(s) return s end
    end
    package.preload["datastorage"] = function()
        return {
            getSettingsDir = function() return tmp_dir end,
            getDataDir = function() return tmp_dir end,
        }
    end
    package.preload["luasettings"] = function()
        return {
            open = function()
                return {
                    readSetting = function(_, k, def)
                        if settings_store[k] == nil then return def end
                        return settings_store[k]
                    end,
                    saveSetting = function(_, k, v) settings_store[k] = v end,
                    flush = function() return true end,
                }
            end,
        }
    end
    package.preload["rapidjson"] = function()
        return { encode = json_encode, decode = json_decode }
    end
    package.preload["lua-ljsqlite3/init"] = function()
        return {
            open = function(_, mode)
                assert_eq(mode, "ro", "SQLite opened strictly read-only")
                return {
                    prepare = function()
                        local idx = 0
                        local fake_rows = {
                            { "透过", "时光尽头", "阳光", "玻璃照进来。", 1710000000, nil, 1710086400, 0, 0 },
                        }
                        return {
                            step = function()
                                idx = idx + 1
                                return fake_rows[idx]
                            end,
                            close = function() end,
                        }
                    end,
                    close = function() end,
                }
            end,
        }
    end
    package.preload["libs/libkoreader-lfs"] = function()
        return {
            attributes = function() return "file" end,
        }
    end
    package.preload["util"] = function()
        return {
            makePath = function() return true end,
        }
    end
    package.preload["logger"] = function()
        return { dbg = function() end, warn = function() end, info = function() end }
    end
    package.preload["ltn12"] = function()
        return {
            source = {
                string = function(s)
                    local done = false
                    return function()
                        if done then return nil end
                        done = true
                        return s
                    end
                end,
            },
            sink = {
                table = function(t)
                    return function(chunk)
                        if chunk then t[#t + 1] = chunk end
                        return 1
                    end
                end,
                file = function(f)
                    return function(chunk)
                        if chunk then f:write(chunk) else f:close() end
                        return 1
                    end
                end,
            },
        }
    end
    package.preload["socketutil"] = function()
        return {
            LARGE_BLOCK_TIMEOUT = 15,
            LARGE_TOTAL_TIMEOUT = 45,
            set_timeout = function() end,
            reset_timeout = function() end,
            table_sink = function(t)
                return function(chunk)
                    if chunk then t[#t + 1] = chunk end
                    return 1
                end
            end,
        }
    end

    local function mock_http_req(req)
        local req_body = ""
        if req.source then
            local c = req.source()
            if c then req_body = c end
        end
        http_calls[#http_calls + 1] = { method = req.method, url = req.url, headers = req.headers, body = req_body }
        local resp_body = "{}"
        local resp_headers = {}
        local code = 200
        if req.url:find("/api/sync/kobo-words", 1, true) then
            resp_body = '{"runId":1,"status":"success","wordsAdded":1,"contextsAdded":1,"skippedArchived":0,"totalReceived":1,"pendingEnrichment":1}'
        elseif req.url:find("/api/srs/review", 1, true) then
            resp_body = '{"card":{"id":"透过","status":"review"},"reviewLogId":42}'
        elseif req.url:find("/api/dataset", 1, true) then
            if req.headers["If-None-Match"] == '"v5"' then
                code = 304
                resp_body = ""
            else
                resp_body = json_encode(sample_dataset)
            end
            resp_headers["etag"] = '"v5"'
        elseif req.url:find("/api/srs", 1, true) then
            resp_body = '{"cards":{},"serverTime":1766894400000,"reviewedToday":0,"newStudiedToday":0}'
        end
        if req.sink and resp_body ~= "" then
            req.sink(resp_body)
        end
        return 1, code, resp_headers, "HTTP/1.1 " .. tostring(code)
    end
    package.preload["socket.http"] = function() return { request = mock_http_req } end
    package.preload["ssl.https"] = function() return { request = mock_http_req } end

    local function make_widget_class()
        local cls = {}
        cls.__index = cls
        function cls:extend(o)
            o = o or {}
            setmetatable(o, self)
            o.__index = o
            return o
        end
        function cls:new(o)
            o = o or {}
            setmetatable(o, self)
            return o
        end
        return cls
    end
    package.preload["ui/widget/container/widgetcontainer"] = make_widget_class
    package.preload["ui/widget/confirmbox"] = make_widget_class
    package.preload["ui/widget/infomessage"] = make_widget_class
    package.preload["ui/widget/textviewer"] = make_widget_class
    package.preload["ui/widget/menu"] = make_widget_class
    package.preload["ui/widget/multiinputdialog"] = function()
        local cls = make_widget_class()
        function cls:onShowKeyboard() end
        function cls:getFields() return { "https://moci.example.test", "tok", "15", tmp_dir } end
        return cls
    end
    package.preload["ui/uimanager"] = function()
        return {
            show = function(_, w) shown_widgets[#shown_widgets + 1] = w end,
            close = function() end,
            forceRePaint = function() end,
            scheduleIn = function(_, _, fn) fn() end,
        }
    end
    package.preload["ui/network/manager"] = function()
        return { runWhenOnline = function(_, fn) fn() end }
    end
    package.preload["dispatcher"] = function()
        return { registerAction = function(_, name, def) registered_actions[name] = def end }
    end
    package.preload["device"] = function()
        return { screen = { getWidth = function() return 1072 end, getHeight = function() return 1448 end } }
    end
    package.preload["apps/reader/readerui"] = function()
        return { showReader = function() end }
    end

    -- Test _meta.lua
    local meta = require("_meta")
    assert_eq(meta.name, "moci", "_meta.name")
    assert_true(type(meta.fullname) == "string" and #meta.fullname > 0, "_meta.fullname")

    -- Test Sync with in-memory file overrides
    local Sync = require("moci_sync")
    Sync.loadCache = function() return store_files.cache end
    Sync.saveCache = function(_, c) store_files.cache = c; return true end
    Sync.loadPendingReviews = function() return store_files.pending or {} end
    Sync.savePendingReviews = function(_, p) store_files.pending = p; return true end

    store_files.pending = {
        { clientReviewId = "kobo-1-1-0001", wordId = "透过", rating = "good", clientReviewedAt = 1766894400000, surface = "kobo" },
    }
    local ok_sync, summary = Sync:syncAll()
    assert_true(ok_sync, "syncAll succeeded: " .. tostring(summary))
    assert_contains(summary, "+1 Kobo words", "sync summary kobo words")
    assert_contains(summary, "1 reviews uploaded", "sync summary reviews")
    assert_contains(summary, "5 total words", "sync summary total words")
    assert_eq(#store_files.pending, 0, "pending reviews flushed")
    assert_eq(settings_store.last_etag, '"v5"', "etag persisted")

    -- Second sync should send If-None-Match and handle 304 cleanly
    local ok_sync2 = Sync:syncAll()
    assert_true(ok_sync2, "second syncAll with 304 succeeded")

    -- Test main.lua registration & menu
    local MoCi = require("main")
    local menu_registered = false
    local inst = MoCi:new{
        ui = {
            menu = {
                registerToMainMenu = function() menu_registered = true end,
            },
        },
    }
    inst:init()
    assert_eq(inst.is_doc_only, false, "works in FileManager and Reader")
    assert_true(menu_registered, "registered to main menu")
    assert_true(registered_actions["moci_study"] ~= nil, "dispatcher moci_study")
    assert_true(registered_actions["moci_sync"] ~= nil, "dispatcher moci_sync")
    assert_true(registered_actions["moci_download_digest"] ~= nil, "dispatcher moci_download_digest")

    local menu_items = {}
    inst:addToMainMenu(menu_items)
    assert_true(menu_items.moci ~= nil, "menu_items.moci registered")
    assert_eq(menu_items.moci.sorting_hint, "tools", "under tools menu")
    assert_eq(#menu_items.moci.sub_item_table, 5, "5 submenu items")
    assert_contains(menu_items.moci.sub_item_table[1].text_func(), "Study Now", "dynamic study label")

    -- Test Study session UI flow (front -> answer -> rate -> undo)
    local Study = require("moci_study")
    shown_widgets = {}
    Study:startSession(inst, { type = "recommended" })
    assert_true(#shown_widgets >= 1, "study front viewer shown")
    local front_viewer = shown_widgets[#shown_widgets]
    -- Tap Show Answer (button 2 in row 1)
    front_viewer.buttons_table[1][2].callback()
    local back_viewer = shown_widgets[#shown_widgets]
    assert_eq(#back_viewer.buttons_table[1], 4, "4 FSRS rating buttons")
    -- Rate Good (button 3 in row 1)
    back_viewer.buttons_table[1][3].callback()
    assert_eq(#store_files.pending, 1, "offline review queued")
    -- Undo Last (row 2 button 1 on next front viewer)
    local next_viewer = shown_widgets[#shown_widgets]
    next_viewer.buttons_table[2][1].callback()
    assert_eq(#store_files.pending, 0, "undo removed unsynced pending review")

    -- Test Clusters menus & cluster detail TextViewer
    local Clusters = require("moci_clusters")
    shown_widgets = {}
    Clusters:showBrowser(inst)
    Clusters:showTiersMenu(inst)
    Clusters:showSemanticClustersMenu(inst)
    Clusters:showClusterDetail(inst, sample_dataset.semanticClusters[1])
    Clusters:showMorphemeMenu(inst)
    assert_eq(#shown_widgets, 5, "all 5 cluster/tier views rendered cleanly")
end)

-- ---------------------------------------------------------------------------
-- Summary
-- ---------------------------------------------------------------------------

print(string.format("\nMoCi Lua tests finished: %d passed, %d failed", passed, failed))
if failed > 0 then
    os.exit(1)
end
