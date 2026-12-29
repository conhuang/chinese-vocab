--[[
MoCi Study — Native KOReader offline-first interactive flashcard UI.

Uses KOReader's TextViewer widget (scrollable Chinese text + e-ink pagination
+ bottom ButtonTable) so long LLM explanations, CC-CEDICT glosses, and contrast
notes never clip on any Kobo screen size.
--]]

local ConfirmBox = require("ui/widget/confirmbox")
local InfoMessage = require("ui/widget/infomessage")
local TextViewer = require("ui/widget/textviewer")
local UIManager = require("ui/uimanager")
local Screen = require("device").screen
local _ = require("gettext")

local Core = require("moci_core")
local Sync = require("moci_sync")

local Study = {}

local function now_ms()
    return os.time() * 1000
end

local function viewer_dimensions()
    return math.floor(Screen:getWidth() * 0.94), math.floor(Screen:getHeight() * 0.90)
end

--- Launch an interactive flashcard session for the given scope.
--- `plugin` is the MoCi main plugin instance (used for Sync / Settings callbacks).
function Study:startSession(plugin, scope, opts)
    local cache = Sync:loadCache()
    if not cache or type(cache.dataset) ~= "table" or type(cache.dataset.words) ~= "table" or #cache.dataset.words == 0 then
        UIManager:show(ConfirmBox:new{
            text = _("No local MoCi vocabulary deck found yet.\n\nSync with your MoCi server to download your flashcards for offline study."),
            ok_text = _("Sync Now"),
            cancel_text = _("Settings"),
            ok_callback = function()
                if plugin and plugin.onMoCiSync then
                    plugin:onMoCiSync()
                end
            end,
            cancel_callback = function()
                if plugin and plugin.showSettingsDialog then
                    plugin:showSettingsDialog()
                end
            end,
        })
        return
    end

    local cfg = Sync:getConfig()
    local pending = Sync:loadPendingReviews()
    local options = opts or {}

    local session = {
        plugin = plugin,
        scope = scope or { type = "recommended" },
        cache = cache,
        dataset = cache.dataset,
        srs = cache.srs.cards,
        pending = pending,
        undoStack = {},
        extraNewAllowed = options.extraNewAllowed or 0,
        dailyNewCap = cfg.daily_new_cap,
        reviewedInSession = 0,
        newInSession = 0,
        currentViewer = nil,
    }

    -- Build lookup map for fast undo jump-back
    session.wordsById = {}
    for i = 1, #session.dataset.words do
        local w = session.dataset.words[i]
        if w and w.id then
            session.wordsById[w.id] = w
        end
    end

    self:_rebuildQueue(session)
    self:_showNextCard(session, nil)
end

function Study:_rebuildQueue(session)
    local new_today = (tonumber(session.cache.srs.newStudiedToday) or 0) + session.newInSession
    session.queueResult = Core.buildStudyQueue(session.dataset, session.srs, session.scope, {
        now = now_ms(),
        dailyNewCap = session.dailyNewCap,
        newStudiedToday = new_today,
        extraNewAllowed = session.extraNewAllowed,
    })
end

function Study:_closeCurrent(session)
    if session.currentViewer then
        local v = session.currentViewer
        session.currentViewer = nil
        UIManager:close(v)
    end
end

function Study:_persist(session)
    session.cache.srs.cards = session.srs
    Sync:saveCache(session.cache)
    Sync:savePendingReviews(session.pending)
end

function Study:_showNextCard(session, forcedWord)
    self:_closeCurrent(session)
    self:_rebuildQueue(session)

    local qr = session.queueResult
    local word = forcedWord
    if not word then
        if #qr.queue > 0 then
            word = qr.queue[1]
        end
    end

    if not word then
        self:_showSessionComplete(session, qr)
        return
    end

    self:_showFront(session, word, false)
end

function Study:_showFront(session, word, showPinyin)
    self:_closeCurrent(session)
    local qr = session.queueResult
    local w, h = viewer_dimensions()

    local card_index = session.reviewedInSession + 1
    local total_est = session.reviewedInSession + math.max(1, #qr.queue)

    local front_text = Core.formatCardFront(word, {
        showPinyin = showPinyin,
        scopeLabel = qr.scopeLabel,
        cardIndex = card_index,
        queueTotal = total_est,
        dueCount = #qr.dueWords,
        newCount = #qr.cappedNewWords,
        cardState = session.srs[word.id],
    })

    local row1 = {}
    if not showPinyin then
        row1[#row1 + 1] = {
            text = _("Pinyin Hint"),
            callback = function()
                self:_showFront(session, word, true)
            end,
        }
    end
    row1[#row1 + 1] = {
        text = _("Show Answer"),
        callback = function()
            self:_showBack(session, word)
        end,
    }

    local row2 = {}
    if #session.undoStack > 0 then
        row2[#row2 + 1] = {
            text = _("Undo Last"),
            callback = function()
                self:_performUndo(session)
            end,
        }
    end
    row2[#row2 + 1] = {
        text = _("Close"),
        callback = function()
            self:_closeCurrent(session)
        end,
    }

    local viewer
    viewer = TextViewer:new{
        title = string.format("MoCi · %s", qr.scopeLabel),
        text = front_text,
        width = w,
        height = h,
        add_default_buttons = false,
        buttons_table = { row1, row2 },
    }
    session.currentViewer = viewer
    UIManager:show(viewer)
end

function Study:_showBack(session, word)
    self:_closeCurrent(session)
    local qr = session.queueResult
    local w, h = viewer_dimensions()
    local prev_state = session.srs[word.id]
    local previews = Core.previewIntervals(word.id, prev_state, now_ms())

    local back_text = Core.formatCardBack(word, {
        dataset = session.dataset,
    })

    local function rate(rating)
        local was_new = (session.srs[word.id] == nil)
        Core.recordLocalReview(session.srs, session.pending, session.undoStack, word.id, rating, now_ms())
        session.reviewedInSession = session.reviewedInSession + 1
        if was_new then
            session.newInSession = session.newInSession + 1
        end
        self:_persist(session)
        self:_showNextCard(session, nil)
    end

    local rating_row = {
        {
            text = string.format("%s %s", _("Again"), previews.again),
            callback = function() rate("again") end,
        },
        {
            text = string.format("%s %s", _("Hard"), previews.hard),
            callback = function() rate("hard") end,
        },
        {
            text = string.format("%s %s", _("Good"), previews.good),
            callback = function() rate("good") end,
        },
        {
            text = string.format("%s %s", _("Easy"), previews.easy),
            callback = function() rate("easy") end,
        },
    }

    local nav_row = {}
    if #session.undoStack > 0 then
        nav_row[#nav_row + 1] = {
            text = _("Undo Last"),
            callback = function()
                self:_performUndo(session)
            end,
        }
    end
    nav_row[#nav_row + 1] = {
        text = _("Close"),
        callback = function()
            self:_closeCurrent(session)
        end,
    }

    local viewer
    viewer = TextViewer:new{
        title = string.format("MoCi · %s", qr.scopeLabel),
        text = back_text,
        width = w,
        height = h,
        add_default_buttons = false,
        buttons_table = { rating_row, nav_row },
    }
    session.currentViewer = viewer
    UIManager:show(viewer)
end

function Study:_performUndo(session)
    local undone = Core.undoLastReview(session.srs, session.pending, session.undoStack)
    if not undone then
        UIManager:show(InfoMessage:new{
            text = _("Nothing to undo."),
            timeout = 2,
        })
        return
    end

    session.reviewedInSession = math.max(0, session.reviewedInSession - 1)
    if undone.wasNew then
        session.newInSession = math.max(0, session.newInSession - 1)
    end
    self:_persist(session)

    local target_word = session.wordsById[undone.wordId]
    if target_word then
        self:_showNextCard(session, target_word)
    else
        self:_showNextCard(session, nil)
    end
end

function Study:_showSessionComplete(session, qr)
    self:_closeCurrent(session)
    local w, h = viewer_dimensions()

    local lines = {
        string.format("Scope: %s", qr.scopeLabel),
        string.format("Studied this session: %d cards", session.reviewedInSession),
        string.format("Mastered in scope: %d / %d", qr.masteredInScope, qr.totalInScope),
        string.format("Pending offline reviews to sync: %d", #session.pending),
        "",
    }

    local buttons_row = {}
    if qr.newCapReached then
        lines[#lines + 1] = string.format(
            "Daily new-card cap (%d) reached! (%d unseen words remain in this scope.)",
            qr.dailyNewCap,
            #qr.newWords
        )
        buttons_row[#buttons_row + 1] = {
            text = _("+10 Extra New"),
            callback = function()
                session.extraNewAllowed = session.extraNewAllowed + 10
                self:_showNextCard(session, nil)
            end,
        }
    else
        lines[#lines + 1] = "All due and available cards in this scope are complete."
    end

    if #session.pending > 0 and session.plugin and session.plugin.onMoCiSync then
        buttons_row[#buttons_row + 1] = {
            text = _("Sync Now"),
            callback = function()
                self:_closeCurrent(session)
                session.plugin:onMoCiSync()
            end,
        }
    end

    if #session.undoStack > 0 then
        buttons_row[#buttons_row + 1] = {
            text = _("Undo Last"),
            callback = function()
                self:_performUndo(session)
            end,
        }
    end

    buttons_row[#buttons_row + 1] = {
        text = _("Close"),
        callback = function()
            self:_closeCurrent(session)
        end,
    }

    local viewer
    viewer = TextViewer:new{
        title = _("MoCi · Session Complete"),
        text = table.concat(lines, "\n"),
        width = w,
        height = math.floor(h * 0.65),
        add_default_buttons = false,
        buttons_table = { buttons_row },
    }
    session.currentViewer = viewer
    UIManager:show(viewer)
end

return Study
