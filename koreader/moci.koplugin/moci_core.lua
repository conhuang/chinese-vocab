--[[
MoCi Core — Pure Lua 5.1 / LuaJIT module with ZERO KOReader UI dependencies.

Provides:
  - Exact FSRS-inspired spaced-repetition scheduler (matches tests/fsrs_golden_vectors.json)
  - Priority -> Cluster study queue builder with scope filters, daily new-card cap,
    and near-synonym anti-interference spacing
  - Offline pending-review queue, local optimistic SRS updates, and 1-step Undo stack
  - E-ink-friendly flashcard front/back and cluster detail text formatters
  - KOReader vocabulary_builder.sqlite3 row mapper for POST /api/sync/kobo-words
--]]

local M = {}

local DAY_MS = 24 * 60 * 60 * 1000
local MINUTE_MS = 60 * 1000
local SEVEN_DAYS_MS = 7 * DAY_MS
local ANTI_INTERFERENCE_WINDOW = 3

M.DAY_MS = DAY_MS
M.MINUTE_MS = MINUTE_MS
M.VALID_RATINGS = { again = true, hard = true, good = true, easy = true }

local SUPERSCRIPT_TONES = {
    [1] = "¹",
    [2] = "²",
    [3] = "³",
    [4] = "⁴",
}

local SOURCE_TYPE_LABELS = {
    kobo = "Kobo Books",
    text = "Web / Text",
    video = "YouTube",
    manual = "Manual",
}

-- ---------------------------------------------------------------------------
-- Helpers (safe against rapidjson.null userdata & Lua 5.1 / LuaJIT quirks)
-- ---------------------------------------------------------------------------

local function is_nil_or_null(v)
    return v == nil or type(v) == "userdata"
end

local function as_str(v, fallback)
    if type(v) == "string" then
        return v
    end
    return fallback or ""
end

local function as_num(v, fallback)
    if is_nil_or_null(v) then
        return fallback
    end
    local n = tonumber(v)
    if n == nil or n ~= n then
        return fallback
    end
    return n
end

local function as_table(v)
    if type(v) == "table" then
        return v
    end
    return nil
end

local function trim(s)
    if type(s) ~= "string" then
        return ""
    end
    return (s:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function shallow_copy(tbl)
    if type(tbl) ~= "table" then
        return nil
    end
    local out = {}
    for k, v in pairs(tbl) do
        out[k] = v
    end
    return out
end

--- Round a non-negative IEEE-754 number half-away-from-zero to `digits` decimals,
--- matching JS `Number(value.toFixed(digits))` and Python `ROUND_HALF_UP`.
local function round_half_up(value, digits)
    local scale = 10 ^ digits
    local scaled = math.floor(value * scale + 0.5)
    return tonumber(string.format("%." .. tostring(digits) .. "f", scaled / scale))
end

--- Match JS `Math.round(value)` for positive numbers.
local function round_int(value)
    return math.floor(value + 0.5)
end

-- ---------------------------------------------------------------------------
-- FSRS-Inspired Spaced Repetition Scheduler
-- ---------------------------------------------------------------------------

function M.getCardStatus(state)
    if type(state) ~= "table" or is_nil_or_null(state.status) then
        return "new"
    end
    return state.status
end

function M.isCardDue(state, nowMs)
    if type(state) ~= "table" then
        return false
    end
    local due_at = as_num(state.dueAt)
    if not due_at then
        return false
    end
    return due_at <= nowMs
end

--- Compute next SrsCardState matching `backend/srs.py` and `web/src/lib/srs.ts`
--- across all 37 golden vectors in `tests/fsrs_golden_vectors.json`.
function M.computeNextReview(wordId, prev, rating, nowMs)
    if not M.VALID_RATINGS[rating] then
        error("Invalid rating: " .. tostring(rating))
    end
    local now = as_num(nowMs) or (os.time() * 1000)

    local prev_tbl = as_table(prev)
    local prev_reps = prev_tbl and as_num(prev_tbl.reps, 0) or 0
    local is_new = (prev_tbl == nil) or (prev_reps == 0)

    local difficulty = (prev_tbl and as_num(prev_tbl.difficulty)) or 5.0
    local stability = (prev_tbl and as_num(prev_tbl.stability)) or 0.0
    local reps = prev_reps
    local lapses = (prev_tbl and as_num(prev_tbl.lapses)) or 0

    local next_interval_ms = 0.0
    local next_status = "learning"

    if is_new then
        if rating == "again" then
            difficulty = 7.0
            stability = 0.25
            lapses = lapses + 1
            next_interval_ms = 10 * MINUTE_MS
            next_status = "learning"
        elseif rating == "hard" then
            difficulty = 6.0
            stability = 0.5
            reps = 1
            next_interval_ms = 12 * 60 * MINUTE_MS
            next_status = "learning"
        elseif rating == "good" then
            difficulty = 5.0
            stability = 1.5
            reps = 1
            next_interval_ms = 1.5 * DAY_MS
            next_status = "review"
        else
            -- easy
            difficulty = 3.5
            stability = 4.0
            reps = 1
            next_interval_ms = 4.0 * DAY_MS
            next_status = "review"
        end
    else
        local cur_stab = math.max(0.5, stability)
        if rating == "again" then
            difficulty = math.min(10.0, difficulty + 1.1)
            stability = math.max(0.3, cur_stab * 0.3)
            lapses = lapses + 1
            next_interval_ms = 10 * MINUTE_MS
            next_status = "learning"
        elseif rating == "hard" then
            difficulty = math.min(10.0, difficulty + 0.35)
            local factor = math.max(1.15, 1.45 - difficulty * 0.03)
            stability = math.max(0.75, cur_stab * factor)
            reps = reps + 1
            next_interval_ms = stability * DAY_MS
            next_status = (stability >= 21) and "mastered" or "review"
        elseif rating == "good" then
            difficulty = math.max(1.0, difficulty - 0.15)
            local factor = math.max(1.6, 2.55 - difficulty * 0.11)
            stability = math.max(1.5, cur_stab * factor)
            reps = reps + 1
            next_interval_ms = stability * DAY_MS
            next_status = (stability >= 21) and "mastered" or "review"
        else
            -- easy
            difficulty = math.max(1.0, difficulty - 0.5)
            local factor = math.max(2.2, 3.4 - difficulty * 0.12)
            stability = math.max(4.0, cur_stab * factor)
            reps = reps + 1
            next_interval_ms = stability * DAY_MS
            next_status = (stability >= 21) and "mastered" or "review"
        end
    end

    return {
        id = wordId,
        status = next_status,
        reps = reps,
        lapses = lapses,
        stability = round_half_up(stability, 2),
        difficulty = round_half_up(difficulty, 2),
        intervalDays = round_half_up(next_interval_ms / DAY_MS, 3),
        dueAt = round_int(now + next_interval_ms),
        lastReviewedAt = now,
    }
end

function M.formatInterval(days)
    local d = as_num(days, 0)
    local mins = round_int(d * 24 * 60)
    if mins < 60 then
        return tostring(math.max(1, mins)) .. "m"
    end
    local hours = round_int(d * 24)
    if hours < 24 then
        return tostring(hours) .. "h"
    end
    if d < 30 then
        return tostring(round_int(d)) .. "d"
    end
    local months = d / 30
    if months < 12 then
        local s = string.format("%.1f", round_half_up(months, 1)):gsub("%.0$", "")
        return s .. "mo"
    end
    local ys = string.format("%.1f", round_half_up(d / 365, 1)):gsub("%.0$", "")
    return ys .. "y"
end

function M.previewIntervals(wordId, prev, nowMs)
    local now = as_num(nowMs) or (os.time() * 1000)
    return {
        again = M.formatInterval(M.computeNextReview(wordId, prev, "again", now).intervalDays),
        hard = M.formatInterval(M.computeNextReview(wordId, prev, "hard", now).intervalDays),
        good = M.formatInterval(M.computeNextReview(wordId, prev, "good", now).intervalDays),
        easy = M.formatInterval(M.computeNextReview(wordId, prev, "easy", now).intervalDays),
    }
end

-- ---------------------------------------------------------------------------
-- Priority -> Cluster Queue Builder + Anti-Interference Spacing
-- ---------------------------------------------------------------------------

local function list_contains(list, target)
    if type(list) ~= "table" then
        return false
    end
    for i = 1, #list do
        if list[i] == target then
            return true
        end
    end
    return false
end

local function compare_study_order(a, b)
    local sa = as_num(a.studyOrder, 999999)
    local sb = as_num(b.studyOrder, 999999)
    if sa ~= sb then
        return sa < sb
    end
    return as_str(a.id) < as_str(b.id)
end

local function compare_priority_desc(a, b)
    local pa = as_num(a.priorityScore, 0)
    local pb = as_num(b.priorityScore, 0)
    if pa ~= pb then
        return pa > pb
    end
    return compare_study_order(a, b)
end

function M.filterWordsByScope(dataset, scope, nowMs)
    local words = (type(dataset) == "table" and as_table(dataset.words)) or {}
    local tiers = (type(dataset) == "table" and as_table(dataset.tiers)) or {}
    local clusters = (type(dataset) == "table" and as_table(dataset.semanticClusters)) or {}
    local sc = as_table(scope) or { type = "recommended" }
    local stype = sc.type or "recommended"
    local now = as_num(nowMs) or (os.time() * 1000)

    local filtered = {}
    local label = "Priority Queue"

    if stype == "recommended" then
        for i = 1, #words do
            filtered[i] = words[i]
        end
        table.sort(filtered, compare_study_order)
        label = string.format("Priority Queue (All %d)", #words)
    elseif stype == "tier" then
        local target_tier = as_num(sc.tier, 1)
        for i = 1, #words do
            if as_num(words[i].priorityTier) == target_tier then
                filtered[#filtered + 1] = words[i]
            end
        end
        table.sort(filtered, compare_study_order)
        local tier_label = ""
        for i = 1, #tiers do
            if as_num(tiers[i].tier) == target_tier then
                tier_label = as_str(tiers[i].label)
                break
            end
        end
        if tier_label ~= "" then
            label = string.format("Tier %d: %s", target_tier, tier_label)
        else
            label = string.format("Tier %d", target_tier)
        end
    elseif stype == "semantic" then
        local cid = as_str(sc.clusterId)
        for i = 1, #words do
            if as_str(words[i].clusterId) == cid then
                filtered[#filtered + 1] = words[i]
            end
        end
        table.sort(filtered, compare_priority_desc)
        label = cid
        for i = 1, #clusters do
            if as_str(clusters[i].id) == cid then
                local zh = as_str(clusters[i].zhName)
                local en = as_str(clusters[i].name)
                if zh ~= "" and en ~= "" then
                    label = zh .. " · " .. en
                elseif en ~= "" then
                    label = en
                end
                break
            end
        end
    elseif stype == "morpheme" then
        local ch = as_str(sc.char)
        for i = 1, #words do
            local w = words[i]
            if list_contains(w.allSharedMorphemes, ch) or list_contains(w.morphemes, ch) then
                filtered[#filtered + 1] = w
            end
        end
        table.sort(filtered, compare_priority_desc)
        label = string.format("Morpheme 「%s」", ch)
    elseif stype == "recent7d" then
        local cutoff = now - SEVEN_DAYS_MS
        for i = 1, #words do
            local w = words[i]
            local kr = as_table(w.koreader)
            local ts = as_num(w.createdAt) or (kr and as_num(kr.createTime) and as_num(kr.createTime) * 1000) or 0
            if ts >= cutoff then
                filtered[#filtered + 1] = w
            end
        end
        table.sort(filtered, function(a, b)
            local ta = as_num(a.createdAt, 0)
            local tb = as_num(b.createdAt, 0)
            if ta ~= tb then
                return ta > tb
            end
            return compare_study_order(a, b)
        end)
        label = "Recently Captured (7d)"
    elseif stype == "seen2x" then
        for i = 1, #words do
            if as_num(words[i].encounterCount, 1) >= 2 then
                filtered[#filtered + 1] = words[i]
            end
        end
        table.sort(filtered, compare_study_order)
        label = "Seen 2+× Across Sources"
    elseif stype == "sourceType" then
        local target_st = as_str(sc.sourceType, "kobo")
        for i = 1, #words do
            local types = as_table(words[i].sourceTypes)
            if types and #types > 0 then
                if list_contains(types, target_st) then
                    filtered[#filtered + 1] = words[i]
                end
            elseif target_st == "kobo" then
                filtered[#filtered + 1] = words[i]
            end
        end
        table.sort(filtered, compare_study_order)
        label = SOURCE_TYPE_LABELS[target_st] or target_st
    elseif stype == "book" then
        local target_book = as_str(sc.book)
        for i = 1, #words do
            if as_str(words[i].book) == target_book then
                filtered[#filtered + 1] = words[i]
            end
        end
        table.sort(filtered, compare_study_order)
        label = target_book ~= "" and target_book or "Book"
    end

    return {
        words = filtered,
        label = label,
    }
end

function M.buildContrastConflictMap(dataset)
    local conflicts = {}
    local function add_pair(a, b)
        if type(a) ~= "string" or type(b) ~= "string" or a == "" or b == "" or a == b then
            return
        end
        if not conflicts[a] then
            conflicts[a] = {}
        end
        conflicts[a][b] = true
        if not conflicts[b] then
            conflicts[b] = {}
        end
        conflicts[b][a] = true
    end

    local words = (type(dataset) == "table" and as_table(dataset.words)) or {}
    for i = 1, #words do
        local w = words[i]
        local wid = as_str(w.id)
        local cws = as_table(w.contrastWords)
        if cws then
            for j = 1, #cws do
                add_pair(wid, cws[j])
            end
        end
    end

    local clusters = (type(dataset) == "table" and as_table(dataset.semanticClusters)) or {}
    for i = 1, #clusters do
        local guides = as_table(clusters[i].contrastGuides)
        if guides then
            for g = 1, #guides do
                local gwords = as_table(guides[g].words)
                if gwords then
                    for a = 1, #gwords do
                        for b = a + 1, #gwords do
                            add_pair(gwords[a], gwords[b])
                        end
                    end
                end
            end
        end
    end

    return conflicts
end

function M.applyAntiInterferenceSpacing(newWords, dataset, windowSize)
    local win = as_num(windowSize, ANTI_INTERFERENCE_WINDOW)
    if type(newWords) ~= "table" or #newWords <= 2 then
        local copy = {}
        if type(newWords) == "table" then
            for i = 1, #newWords do
                copy[i] = newWords[i]
            end
        end
        return copy
    end

    local conflicts = M.buildContrastConflictMap(dataset)
    local remaining = {}
    for i = 1, #newWords do
        remaining[i] = newWords[i]
    end
    local scheduled = {}

    while #remaining > 0 do
        local pick_idx = 1
        local sched_len = #scheduled
        if sched_len > 0 then
            local start_idx = math.max(1, sched_len - win + 1)
            for idx = 1, #remaining do
                local cand = remaining[idx]
                local peers = conflicts[as_str(cand.id)]
                local has_conflict = false
                if peers then
                    for r = start_idx, sched_len do
                        if peers[as_str(scheduled[r].id)] then
                            has_conflict = true
                            break
                        end
                    end
                end
                if not has_conflict then
                    pick_idx = idx
                    break
                end
            end
        end

        local picked = table.remove(remaining, pick_idx)
        scheduled[#scheduled + 1] = picked
    end

    return scheduled
end

function M.buildStudyQueue(dataset, srsMap, scope, opts)
    local options = as_table(opts) or {}
    local now = as_num(options.now) or (os.time() * 1000)
    local daily_new_cap = math.max(0, math.floor(as_num(options.dailyNewCap, 0)))
    local new_studied_today = math.max(0, math.floor(as_num(options.newStudiedToday, 0)))
    local extra_new_allowed = math.max(0, math.floor(as_num(options.extraNewAllowed, 0)))
    local srs = as_table(srsMap) or {}

    local scoped = M.filterWordsByScope(dataset, scope, now)
    local words = scoped.words

    local due_words = {}
    local raw_new_words = {}
    local mastered_in_scope = 0
    local studied_in_scope = 0

    for i = 1, #words do
        local w = words[i]
        local st = as_table(srs[w.id])
        if not st then
            raw_new_words[#raw_new_words + 1] = w
        else
            studied_in_scope = studied_in_scope + 1
            if st.status == "mastered" then
                mastered_in_scope = mastered_in_scope + 1
            end
            if M.isCardDue(st, now) then
                due_words[#due_words + 1] = w
            end
        end
    end

    table.sort(due_words, function(a, b)
        local da = (srs[a.id] and as_num(srs[a.id].dueAt, 0)) or 0
        local db = (srs[b.id] and as_num(srs[b.id].dueAt, 0)) or 0
        if da ~= db then
            return da < db
        end
        return compare_study_order(a, b)
    end)

    local new_words = M.applyAntiInterferenceSpacing(raw_new_words, dataset, options.windowSize)

    local remaining_new_budget = nil
    local capped_new_words = new_words
    local new_cap_reached = false

    if daily_new_cap > 0 then
        remaining_new_budget = math.max(0, daily_new_cap + extra_new_allowed - new_studied_today)
        capped_new_words = {}
        local limit = math.min(#new_words, remaining_new_budget)
        for i = 1, limit do
            capped_new_words[i] = new_words[i]
        end
        new_cap_reached = (remaining_new_budget == 0) and (#new_words > 0)
    end

    local queue = {}
    for i = 1, #due_words do
        queue[#queue + 1] = due_words[i]
    end
    for i = 1, #capped_new_words do
        queue[#queue + 1] = capped_new_words[i]
    end

    return {
        dueWords = due_words,
        newWords = new_words,
        cappedNewWords = capped_new_words,
        queue = queue,
        totalInScope = #words,
        studiedInScope = studied_in_scope,
        masteredInScope = mastered_in_scope,
        scopeLabel = scoped.label,
        dailyNewCap = daily_new_cap,
        newStudiedToday = new_studied_today,
        remainingNewBudget = remaining_new_budget,
        newCapReached = new_cap_reached,
    }
end

-- ---------------------------------------------------------------------------
-- Offline Pending-Review Queue & 1-Step Undo
-- ---------------------------------------------------------------------------

local _review_seq = 0

function M.generateClientReviewId(wordId, nowMs, seq)
    local ts = as_num(nowMs) or (os.time() * 1000)
    if seq == nil then
        _review_seq = _review_seq + 1
        seq = _review_seq
    end
    -- Stable ASCII identifier <= 128 chars matching backend ReviewRequest.clientReviewId
    local hash = 0
    local s = as_str(wordId)
    for i = 1, #s do
        hash = (hash * 31 + string.byte(s, i)) % 65536
    end
    return string.format("kobo-%d-%d-%04x", math.floor(ts), math.floor(seq), hash)
end

--- Apply an optimistic local FSRS review, append to `pendingList`, and push onto `undoStack`.
function M.recordLocalReview(srsMap, pendingList, undoStack, wordId, rating, nowMs, seq)
    local now = as_num(nowMs) or (os.time() * 1000)
    local prev = as_table(srsMap[wordId])
    local prev_copy = shallow_copy(prev)
    local next_card = M.computeNextReview(wordId, prev, rating, now)

    srsMap[wordId] = next_card

    local client_id = M.generateClientReviewId(wordId, now, seq)
    local pending_item = {
        clientReviewId = client_id,
        wordId = wordId,
        rating = rating,
        clientReviewedAt = now,
        surface = "kobo",
    }
    pendingList[#pendingList + 1] = pending_item

    local undo_entry = {
        wordId = wordId,
        prevState = prev_copy,
        clientReviewId = client_id,
        wasNew = (prev_copy == nil),
        reviewedAt = now,
    }
    undoStack[#undoStack + 1] = undo_entry

    return {
        card = next_card,
        pendingItem = pending_item,
        undoEntry = undo_entry,
    }
end

--- Pop the top entry from `undoStack`, restore `srsMap[wordId]`, and cancel the matching
--- unsynced item from `pendingList` if still present locally.
function M.undoLastReview(srsMap, pendingList, undoStack)
    if type(undoStack) ~= "table" or #undoStack == 0 then
        return nil
    end

    local entry = table.remove(undoStack)
    srsMap[entry.wordId] = entry.prevState -- nil cleanly deletes key back to "new"

    local removed_from_pending = false
    if type(pendingList) == "table" then
        for i = #pendingList, 1, -1 do
            if pendingList[i] and pendingList[i].clientReviewId == entry.clientReviewId then
                table.remove(pendingList, i)
                removed_from_pending = true
                break
            end
        end
    end

    return {
        wordId = entry.wordId,
        restoredCard = entry.prevState,
        wasNew = entry.wasNew,
        clientReviewId = entry.clientReviewId,
        removedFromPending = removed_from_pending,
        needsServerUndo = not removed_from_pending,
    }
end

--- Return a new array containing only pending reviews whose `clientReviewId` is NOT in `ackedIds`.
function M.reconcilePendingAcks(pendingList, ackedIds)
    local remaining = {}
    if type(pendingList) ~= "table" then
        return remaining
    end
    local ack_map = as_table(ackedIds) or {}
    for i = 1, #pendingList do
        local item = pendingList[i]
        if item and not ack_map[item.clientReviewId] then
            remaining[#remaining + 1] = item
        end
    end
    return remaining
end

--- Replay any remaining unsynced local pending reviews on top of server SRS cards
--- so offline progress stays visible even after a partial sync.
function M.mergeServerSrs(serverCards, pendingList)
    local merged = {}
    if type(serverCards) == "table" then
        for wid, card in pairs(serverCards) do
            if type(card) == "table" then
                merged[wid] = shallow_copy(card)
            end
        end
    end
    if type(pendingList) == "table" then
        for i = 1, #pendingList do
            local item = pendingList[i]
            if item and item.wordId and M.VALID_RATINGS[item.rating] then
                merged[item.wordId] = M.computeNextReview(
                    item.wordId,
                    merged[item.wordId],
                    item.rating,
                    as_num(item.clientReviewedAt) or (os.time() * 1000)
                )
            end
        end
    end
    return merged
end

-- ---------------------------------------------------------------------------
-- E-Ink Card & Cluster Text Formatters
-- ---------------------------------------------------------------------------

--- Format tone-marked pinyin with explicit tone numbers for monochrome e-ink screens.
--- Example: `tòu4 guò4` (or `tòu⁴ guò⁴` when `useSuperscript = true`). Neutral tone 5 omits digit.
function M.formatPinyinWithTones(word, useSuperscript)
    if type(word) ~= "table" then
        return ""
    end
    local syllables = as_table(word.syllables)
    if syllables and #syllables > 0 then
        local parts = {}
        for i = 1, #syllables do
            local s = syllables[i]
            local txt = as_str(s.text)
            local tone = as_num(s.tone, 5)
            if txt ~= "" then
                if tone >= 1 and tone <= 4 then
                    local suffix = useSuperscript and SUPERSCRIPT_TONES[tone] or tostring(tone)
                    parts[#parts + 1] = txt .. suffix
                else
                    parts[#parts + 1] = txt
                end
            end
        end
        if #parts > 0 then
            return table.concat(parts, " ")
        end
    end
    return as_str(word.pinyin)
end

--- Build the primary book/encounter context sentence with `【target】` highlight.
function M.formatContextSentence(word)
    if type(word) ~= "table" then
        return "", ""
    end

    local headword = as_str(word.word, as_str(word.id))
    local ctx = as_table(word.context)
    local encounters = as_table(word.contexts)
    local primary = (encounters and #encounters > 0 and as_table(encounters[1])) or nil

    local prev_txt = ""
    local next_txt = ""
    local full_txt = ""
    local matched = headword
    local source_title = as_str(word.book)

    if primary then
        prev_txt = trim(as_str(primary.prev))
        next_txt = trim(as_str(primary.next))
        full_txt = trim(as_str(primary.full))
        local m = trim(as_str(primary.matchedText))
        if m ~= "" then
            matched = m
        end
        local st = trim(as_str(primary.sourceTitle))
        if st ~= "" then
            source_title = st
        end
    elseif ctx then
        prev_txt = trim(as_str(ctx.prev))
        next_txt = trim(as_str(ctx.next))
        full_txt = trim(as_str(ctx.full))
    end

    local sentence = ""
    if prev_txt ~= "" or next_txt ~= "" then
        sentence = prev_txt .. "【" .. matched .. "】" .. next_txt
    elseif full_txt ~= "" then
        -- Highlight first plain occurrence of matched word inside full sentence
        local s_idx, e_idx = string.find(full_txt, matched, 1, true)
        if s_idx then
            sentence = string.sub(full_txt, 1, s_idx - 1)
                .. "【" .. matched .. "】"
                .. string.sub(full_txt, e_idx + 1)
        else
            sentence = full_txt
        end
    end

    return sentence, source_title
end

local function format_badges(word)
    local parts = {}
    local tier = as_num(word.priorityTier)
    if tier then
        parts[#parts + 1] = "Tier " .. tostring(tier)
    end
    local pos = trim(as_str(word.pos))
    if pos ~= "" then
        parts[#parts + 1] = pos
    end
    local hsk = as_num(word.hsk, 0)
    if hsk and hsk > 0 then
        parts[#parts + 1] = "HSK " .. tostring(hsk)
    end
    local reg = trim(as_str(word.register))
    if reg ~= "" and reg ~= "general" then
        parts[#parts + 1] = reg
    end
    local rank = as_num(word.priorityRank, 0)
    if rank and rank > 0 then
        parts[#parts + 1] = "#" .. tostring(rank)
    end
    return table.concat(parts, " · ")
end

local function find_cluster_by_id(dataset, clusterId)
    if type(dataset) ~= "table" or type(clusterId) ~= "string" or clusterId == "" then
        return nil
    end
    local clusters = as_table(dataset.semanticClusters)
    if not clusters then
        return nil
    end
    for i = 1, #clusters do
        if clusters[i] and clusters[i].id == clusterId then
            return clusters[i]
        end
    end
    return nil
end

function M.formatCardFront(word, opts)
    local o = as_table(opts) or {}
    local lines = {}

    local headword = as_str(word.word, as_str(word.id))
    local status_parts = {}
    if o.cardIndex and o.queueTotal then
        status_parts[#status_parts + 1] = string.format("Card %d/%d", o.cardIndex, o.queueTotal)
    end
    if o.dueCount ~= nil and o.newCount ~= nil then
        status_parts[#status_parts + 1] = string.format("Due %d · New %d", o.dueCount, o.newCount)
    end
    local st_tbl = as_table(o.cardState)
    local card_status = M.getCardStatus(st_tbl)
    status_parts[#status_parts + 1] = string.upper(card_status)

    if #status_parts > 0 then
        lines[#lines + 1] = table.concat(status_parts, "  |  ")
    end

    local badges = format_badges(word)
    if badges ~= "" then
        lines[#lines + 1] = badges
    end

    lines[#lines + 1] = "────────────────────────────"
    lines[#lines + 1] = ""
    lines[#lines + 1] = "    " .. headword
    lines[#lines + 1] = ""

    if o.showPinyin then
        local py = M.formatPinyinWithTones(word, o.useSuperscript)
        if py ~= "" then
            lines[#lines + 1] = "    Pinyin: " .. py
            lines[#lines + 1] = ""
        end
    end

    local sentence, source_title = M.formatContextSentence(word)
    if sentence ~= "" then
        lines[#lines + 1] = "Context:"
        lines[#lines + 1] = sentence
        if source_title ~= "" then
            lines[#lines + 1] = "  — 《" .. source_title .. "》"
        end
    end

    local enc_count = as_num(word.encounterCount, 1)
    if enc_count and enc_count >= 2 then
        lines[#lines + 1] = ""
        lines[#lines + 1] = string.format("Seen %d× across your reading", enc_count)
    end

    return table.concat(lines, "\n")
end

function M.formatCardBack(word, opts)
    local o = as_table(opts) or {}
    local lines = {}

    local headword = as_str(word.word, as_str(word.id))
    local py = M.formatPinyinWithTones(word, o.useSuperscript)

    -- Collect unique Traditional form from CC-CEDICT if different from headword
    local dict = as_table(word.dictionary)
    local entries = dict and as_table(dict.entries) or nil
    local trad_form = nil
    if entries then
        for i = 1, #entries do
            local e = entries[i]
            if e and type(e.traditional) == "string" and e.traditional ~= "" and e.traditional ~= headword then
                trad_form = e.traditional
                break
            end
        end
    end

    -- Header: headword + traditional + tone-numbered pinyin
    local header = headword
    if trad_form then
        header = header .. "  (繁: " .. trad_form .. ")"
    end
    lines[#lines + 1] = header
    if py ~= "" then
        lines[#lines + 1] = py
    end

    local badges = format_badges(word)
    if badges ~= "" then
        lines[#lines + 1] = badges
    end
    lines[#lines + 1] = "────────────────────────────"

    -- Book context sentence
    local sentence, source_title = M.formatContextSentence(word)
    if sentence ~= "" then
        lines[#lines + 1] = sentence
        if source_title ~= "" then
            lines[#lines + 1] = "  — 《" .. source_title .. "》"
        end
        lines[#lines + 1] = ""
    end

    -- 1. LLM Contextual Explanation & Usage
    local ctx_meaning = trim(as_str(word.contextMeaning))
    local meaning = trim(as_str(word.meaning))
    local usage_note = trim(as_str(word.usageNote))
    local full_expr = trim(as_str(word.fullExpression))

    if ctx_meaning ~= "" or meaning ~= "" or usage_note ~= "" then
        lines[#lines + 1] = "■ Contextual Explanation"
        if ctx_meaning ~= "" then
            lines[#lines + 1] = ctx_meaning
            if meaning ~= "" and meaning ~= ctx_meaning then
                lines[#lines + 1] = "Core meaning: " .. meaning
            end
        elseif meaning ~= "" then
            lines[#lines + 1] = meaning
        end
        if full_expr ~= "" then
            lines[#lines + 1] = "Full expression: " .. full_expr
        end
        if usage_note ~= "" then
            lines[#lines + 1] = "Usage: " .. usage_note
        end
        lines[#lines + 1] = ""
    elseif as_str(word.enrichmentStatus) == "pending" then
        lines[#lines + 1] = "■ Contextual Explanation"
        lines[#lines + 1] = "(LLM enrichment pending on server)"
        lines[#lines + 1] = ""
    end

    -- 2. CC-CEDICT Dictionary
    if entries and #entries > 0 then
        local exact = dict.exactMatch
        lines[#lines + 1] = exact and "■ Dictionary (CC-CEDICT)" or "■ Dictionary (CC-CEDICT · components)"
        for i = 1, #entries do
            local e = entries[i]
            local e_head = as_str(e.headword, headword)
            local e_trad = (type(e.traditional) == "string" and e.traditional ~= "" and e.traditional ~= e_head)
                and (" / " .. e.traditional) or ""
            local e_py = trim(as_str(e.pinyin))
            local defs = as_table(e.definitions) or {}
            local def_str = table.concat(defs, "; ")
            if e_head ~= headword or #entries > 1 then
                lines[#lines + 1] = string.format("• %s%s [%s]: %s", e_head, e_trad, e_py, def_str)
            else
                lines[#lines + 1] = "• " .. def_str
            end
            local cls = as_table(e.classifiers)
            if cls and #cls > 0 then
                lines[#lines + 1] = "  Measure words (CL): " .. table.concat(cls, ", ")
            end
        end
        lines[#lines + 1] = ""
    end

    -- 3. Contrast & Nuance
    local contrast_note = trim(as_str(word.contrastNote))
    local contrast_words = as_table(word.contrastWords) or {}
    if contrast_note ~= "" or #contrast_words > 0 then
        lines[#lines + 1] = "■ Contrast & Nuance"
        if #contrast_words > 0 then
            lines[#lines + 1] = "Compare with: " .. table.concat(contrast_words, " · ")
        end
        if contrast_note ~= "" then
            lines[#lines + 1] = contrast_note
        end
        lines[#lines + 1] = ""
    end

    -- 4. Shared Morphemes & Semantic Cluster Siblings
    local morphemes = as_table(word.morphemes) or {}
    local peers = as_table(word.morphemePeers) or {}
    local cluster = find_cluster_by_id(o.dataset, as_str(word.clusterId))

    if #morphemes > 0 or #peers > 0 or cluster then
        lines[#lines + 1] = "■ Connections"
        if #morphemes > 0 then
            local m_line = "Shared morphemes: " .. table.concat(morphemes, "、")
            if #peers > 0 then
                local shown = {}
                local max_p = math.min(#peers, 8)
                for i = 1, max_p do
                    shown[i] = peers[i]
                end
                m_line = m_line .. " → " .. table.concat(shown, " · ")
                if #peers > max_p then
                    m_line = m_line .. string.format(" (+%d)", #peers - max_p)
                end
            end
            lines[#lines + 1] = m_line
        end

        if cluster then
            local cname = as_str(cluster.zhName)
            if as_str(cluster.name) ~= "" then
                cname = (cname ~= "" and (cname .. " · ") or "") .. as_str(cluster.name)
            end
            lines[#lines + 1] = "Cluster: " .. cname
            local cwords = as_table(cluster.words) or {}
            local siblings = {}
            for i = 1, #cwords do
                if cwords[i] ~= word.id then
                    siblings[#siblings + 1] = cwords[i]
                    if #siblings >= 10 then
                        break
                    end
                end
            end
            if #siblings > 0 then
                lines[#lines + 1] = "Siblings: " .. table.concat(siblings, " · ")
            end
        end
    end

    return table.concat(lines, "\n")
end

--- Format a semantic cluster's summary, Contrast Guides, and member word list for TextViewer.
function M.formatClusterDetail(cluster, dataset, srsMap)
    local lines = {}
    local srs = as_table(srsMap) or {}
    local words_by_id = {}
    if type(dataset) == "table" and type(dataset.words) == "table" then
        for i = 1, #dataset.words do
            local w = dataset.words[i]
            if w and w.id then
                words_by_id[w.id] = w
            end
        end
    end

    local zh = as_str(cluster.zhName)
    local en = as_str(cluster.name)
    lines[#lines + 1] = (zh ~= "" and (zh .. " · ") or "") .. en
    local summary = trim(as_str(cluster.summary))
    if summary ~= "" then
        lines[#lines + 1] = summary
    end

    local cwords = as_table(cluster.words) or {}
    local studied = 0
    local mastered = 0
    for i = 1, #cwords do
        local st = as_table(srs[cwords[i]])
        if st then
            studied = studied + 1
            if st.status == "mastered" then
                mastered = mastered + 1
            end
        end
    end
    lines[#lines + 1] = string.format(
        "%d words · %d studied · %d mastered · avg priority %.1f",
        #cwords,
        studied,
        mastered,
        as_num(cluster.avgPriority, 0)
    )
    lines[#lines + 1] = "────────────────────────────"
    lines[#lines + 1] = ""

    local guides = as_table(cluster.contrastGuides) or {}
    if #guides > 0 then
        lines[#lines + 1] = "■ Contrast Guides"
        for i = 1, #guides do
            local g = guides[i]
            local gwords = as_table(g.words) or {}
            lines[#lines + 1] = string.format("%d. %s", i, table.concat(gwords, " vs "))
            local note = trim(as_str(g.note))
            if note ~= "" then
                lines[#lines + 1] = "   " .. note
            end
            lines[#lines + 1] = ""
        end
    end

    lines[#lines + 1] = string.format("■ Words (%d)", #cwords)
    for i = 1, #cwords do
        local wid = cwords[i]
        local w = words_by_id[wid]
        local st = as_table(srs[wid])
        local tag = st and (st.status == "mastered" and "✓ " or "• ") or "○ "
        if w then
            local py = M.formatPinyinWithTones(w)
            local short_def = trim(as_str(w.meaning))
            if short_def == "" then
                local dict = as_table(w.dictionary)
                local ents = dict and as_table(dict.entries)
                if ents and ents[1] and ents[1].definitions and ents[1].definitions[1] then
                    short_def = as_str(ents[1].definitions[1])
                end
            end
            lines[#lines + 1] = string.format("%s%s [%s] — %s", tag, wid, py, short_def)
        else
            lines[#lines + 1] = tag .. tostring(wid)
        end
    end

    return table.concat(lines, "\n")
end

-- ---------------------------------------------------------------------------
-- KOReader vocabulary_builder.sqlite3 Row Mapper -> POST /api/sync/kobo-words
-- ---------------------------------------------------------------------------

--- Map a single SQLite row (positional array from ljsqlite3 stmt:step() OR named table)
--- into the exact JSON object expected by `POST /api/sync/kobo-words`.
--- Expected positional order:
---   1: word, 2: book (title.name), 3: prev_context, 4: next_context,
---   5: create_time, 6: review_time, 7: due_time, 8: review_count, 9: streak_count
function M.mapKoboSqliteRow(row)
    if type(row) ~= "table" then
        return nil
    end

    local is_named = (row.word ~= nil)
    local raw_word = is_named and row.word or row[1]
    local word = trim(as_str(raw_word))
    if word == "" then
        return nil
    end

    local raw_book = is_named and (row.book or row.title_name or row.title) or row[2]
    local raw_prev = is_named and (row.prev_context or row.prevContext) or row[3]
    local raw_next = is_named and (row.next_context or row.nextContext) or row[4]
    local raw_create = is_named and (row.create_time or row.createTime) or row[5]
    local raw_review = is_named and (row.review_time or row.reviewTime) or row[6]
    local raw_due = is_named and (row.due_time or row.dueTime) or row[7]
    local raw_rev_cnt = is_named and (row.review_count or row.reviewCount) or row[8]
    local raw_streak = is_named and (row.streak_count or row.streakCount) or row[9]

    local item = {
        word = word,
    }

    local book = trim(as_str(raw_book))
    if book ~= "" then
        item.book = book
    end

    local prev_ctx = as_str(raw_prev)
    if trim(prev_ctx) ~= "" then
        item.prevContext = prev_ctx
    end

    local next_ctx = as_str(raw_next)
    if trim(next_ctx) ~= "" then
        item.nextContext = next_ctx
    end

    local create_time = as_num(raw_create)
    if create_time ~= nil then
        item.createTime = math.floor(create_time)
    end

    local review_time = as_num(raw_review)
    if review_time ~= nil and review_time > 0 then
        item.reviewTime = math.floor(review_time)
    end

    local due_time = as_num(raw_due)
    if due_time ~= nil then
        item.dueTime = math.floor(due_time)
    end

    local review_count = as_num(raw_rev_cnt, 0)
    item.reviewCount = math.max(0, math.floor(review_count))

    local streak_count = as_num(raw_streak, 0)
    item.streakCount = math.max(0, math.floor(streak_count))

    return item
end

--- Convert an array of SQLite rows into the `{ words = { ... } }` JSON payload for
--- `POST /api/sync/kobo-words`, enforcing the server's max-items limit (default 5000).
function M.buildKoboSyncPayload(rows, maxItems)
    local cap = as_num(maxItems, 5000)
    local out = {}
    local skipped = 0

    if type(rows) == "table" then
        for i = 1, #rows do
            local mapped = M.mapKoboSqliteRow(rows[i])
            if mapped then
                if #out < cap then
                    out[#out + 1] = mapped
                else
                    skipped = skipped + 1
                end
            else
                skipped = skipped + 1
            end
        end
    end

    return { words = out }, skipped
end

return M
