--[[
MoCi Clusters & Tiers — Native KOReader Menu screens for browsing and studying:
  1. Priority Tiers (Tier 1–4 with counts, due counts & studied/mastered progress)
  2. Semantic & Contrast Clusters (18+ clusters; open to read Contrast Guides in
     TextViewer or tap "Study This Cluster" directly)
  3. Shared-Character Morpheme Families (tap any character family to study it)
  4. Books / Sources
--]]

local InfoMessage = require("ui/widget/infomessage")
local Menu = require("ui/widget/menu")
local TextViewer = require("ui/widget/textviewer")
local UIManager = require("ui/uimanager")
local Screen = require("device").screen
local _ = require("gettext")

local Core = require("moci_core")
local Study = require("moci_study")
local Sync = require("moci_sync")

local Clusters = {}

local function now_ms()
    return os.time() * 1000
end

local function load_ready_cache()
    local cache = Sync:loadCache()
    if not cache or type(cache.dataset) ~= "table" or type(cache.dataset.words) ~= "table" then
        UIManager:show(InfoMessage:new{
            text = _("No local MoCi deck cached yet.\nRun MoCi -> Sync with MoCi Server first."),
            timeout = 4,
        })
        return nil
    end
    return cache
end

local function show_menu(title, items)
    local menu
    menu = Menu:new{
        title = title,
        item_table = items,
        is_borderless = true,
        is_popout = false,
        width = Screen:getWidth(),
        height = Screen:getHeight(),
        single_line = false,
        multilines_forced = true,
        close_callback = function()
            UIManager:close(menu)
        end,
    }
    UIManager:show(menu)
    return menu
end

--- Top-level Browse menu (Tiers, Semantic Clusters, Morpheme Families, Books).
function Clusters:showBrowser(plugin)
    local cache = load_ready_cache()
    if not cache then
        return
    end
    local ds = cache.dataset
    local srs = cache.srs.cards or {}
    local tiers = ds.tiers or {}
    local sem_clusters = ds.semanticClusters or {}
    local morph_clusters = ds.morphemeClusters or {}
    local books = ds.books or {}

    local content_morph_count = 0
    for i = 1, #morph_clusters do
        if not morph_clusters[i].isFunctionChar then
            content_morph_count = content_morph_count + 1
        end
    end

    local items = {
        {
            text = _("Priority Tiers (Tier 1–4)"),
            mandatory = string.format("%d tiers", #tiers > 0 and #tiers or 4),
            callback = function()
                self:showTiersMenu(plugin)
            end,
        },
        {
            text = _("Semantic & Contrast Clusters"),
            mandatory = string.format("%d clusters", #sem_clusters),
            callback = function()
                self:showSemanticClustersMenu(plugin)
            end,
        },
        {
            text = _("Shared-Character Morpheme Families"),
            mandatory = string.format("%d roots", content_morph_count),
            callback = function()
                self:showMorphemeMenu(plugin)
            end,
        },
        {
            text = _("By Book / Source"),
            mandatory = string.format("%d books", #books),
            callback = function()
                self:showBooksMenu(plugin)
            end,
        },
    }

    -- Quick count of due cards across whole deck
    local full_q = Core.buildStudyQueue(ds, srs, { type = "recommended" }, { now = now_ms(), dailyNewCap = 0 })
    items[#items + 1] = {
        text = _("Study Full Priority Queue"),
        mandatory = string.format("%d due · %d total", #full_q.dueWords, full_q.totalInScope),
        callback = function()
            Study:startSession(plugin, { type = "recommended" })
        end,
    }

    show_menu(_("MoCi · Browse Clusters & Tiers"), items)
end

--- Priority Tiers 1–4 with live counts & studied/mastered progress.
function Clusters:showTiersMenu(plugin)
    local cache = load_ready_cache()
    if not cache then
        return
    end
    local ds = cache.dataset
    local srs = cache.srs.cards or {}
    local tiers = ds.tiers or {}
    local now = now_ms()

    local items = {}
    for tier_num = 1, 4 do
        local meta = nil
        for i = 1, #tiers do
            if tonumber(tiers[i].tier) == tier_num then
                meta = tiers[i]
                break
            end
        end
        local q = Core.buildStudyQueue(ds, srs, { type = "tier", tier = tier_num }, { now = now, dailyNewCap = 0 })
        local label = meta and meta.label or ("Tier " .. tostring(tier_num))
        local zh = meta and meta.zhLabel or ""
        local title_str = string.format("Tier %d · %s%s", tier_num, label, zh ~= "" and (" (" .. zh .. ")") or "")
        local stats_str = string.format(
            "%d words · %d due · %d/%d studied",
            q.totalInScope,
            #q.dueWords,
            q.studiedInScope,
            q.totalInScope
        )
        items[#items + 1] = {
            text = title_str,
            mandatory = stats_str,
            callback = function()
                Study:startSession(plugin, { type = "tier", tier = tier_num })
            end,
        }
    end

    show_menu(_("MoCi · Study by Priority Tier"), items)
end

--- Semantic & Contrast Clusters list; tapping opens Contrast Guide TextViewer + Study button.
function Clusters:showSemanticClustersMenu(plugin)
    local cache = load_ready_cache()
    if not cache then
        return
    end
    local ds = cache.dataset
    local srs = cache.srs.cards or {}
    local sem_clusters = ds.semanticClusters or {}
    local now = now_ms()

    local items = {}
    for i = 1, #sem_clusters do
        local c = sem_clusters[i]
        local q = Core.buildStudyQueue(ds, srs, { type = "semantic", clusterId = c.id }, { now = now, dailyNewCap = 0 })
        local guide_cnt = (type(c.contrastGuides) == "table") and #c.contrastGuides or 0
        local title_str = string.format("%s · %s", c.zhName or "", c.name or c.id)
        local stats_str = string.format(
            "%d words · %d due%s",
            q.totalInScope,
            #q.dueWords,
            guide_cnt > 0 and string.format(" · %d guides", guide_cnt) or ""
        )
        items[#items + 1] = {
            text = title_str,
            mandatory = stats_str,
            callback = function()
                self:showClusterDetail(plugin, c)
            end,
        }
    end

    show_menu(string.format(_("MoCi · Semantic Clusters (%d)"), #items), items)
end

--- Open a Semantic Cluster in TextViewer to read its Contrast Guides or launch Study / Digest.
function Clusters:showClusterDetail(plugin, cluster)
    local cache = load_ready_cache()
    if not cache then
        return
    end
    local detail_text = Core.formatClusterDetail(cluster, cache.dataset, cache.srs.cards or {})

    local viewer
    local buttons = {
        {
            {
                text = _("Study This Cluster"),
                callback = function()
                    UIManager:close(viewer)
                    Study:startSession(plugin, { type = "semantic", clusterId = cluster.id })
                end,
            },
            {
                text = _("Download Digest EPUB"),
                callback = function()
                    UIManager:close(viewer)
                    if plugin and plugin.onMoCiDownloadDigest then
                        plugin:onMoCiDownloadDigest({
                            scope = "all",
                            clusterId = cluster.id,
                            limit = 50,
                        })
                    end
                end,
            },
            {
                text = _("Close"),
                callback = function()
                    UIManager:close(viewer)
                end,
            },
        },
    }

    viewer = TextViewer:new{
        title = string.format("%s · %s", cluster.zhName or "", cluster.name or cluster.id),
        text = detail_text,
        width = math.floor(Screen:getWidth() * 0.94),
        height = math.floor(Screen:getHeight() * 0.90),
        add_default_buttons = false,
        buttons_table = buttons,
    }
    UIManager:show(viewer)
end

--- Shared-Character Morpheme Families menu.
function Clusters:showMorphemeMenu(plugin)
    local cache = load_ready_cache()
    if not cache then
        return
    end
    local ds = cache.dataset
    local srs = cache.srs.cards or {}
    local morphs = ds.morphemeClusters or {}
    local now = now_ms()

    local items = {}
    for i = 1, #morphs do
        local m = morphs[i]
        local q = Core.buildStudyQueue(ds, srs, { type = "morpheme", char = m.char }, { now = now, dailyNewCap = 0 })
        local preview_words = {}
        if type(m.words) == "table" then
            for j = 1, math.min(4, #m.words) do
                preview_words[j] = m.words[j]
            end
        end
        local prefix = m.isFunctionChar and "[func] " or ""
        local title_str = string.format(
            "%s「%s」 (%s)  %s",
            prefix,
            m.char or "",
            m.pinyin or "",
            table.concat(preview_words, " · ")
        )
        local stats_str = string.format("%d words · %d due", q.totalInScope, #q.dueWords)
        items[#items + 1] = {
            text = title_str,
            mandatory = stats_str,
            callback = function()
                Study:startSession(plugin, { type = "morpheme", char = m.char })
            end,
        }
    end

    show_menu(string.format(_("MoCi · Morpheme Families (%d)"), #items), items)
end

--- Books / Sources menu.
function Clusters:showBooksMenu(plugin)
    local cache = load_ready_cache()
    if not cache then
        return
    end
    local ds = cache.dataset
    local srs = cache.srs.cards or {}
    local books = ds.books or {}
    local now = now_ms()

    local items = {}
    for i = 1, #books do
        local b = books[i]
        local q = Core.buildStudyQueue(ds, srs, { type = "book", book = b.name }, { now = now, dailyNewCap = 0 })
        items[#items + 1] = {
            text = b.name or _("Unknown"),
            mandatory = string.format("%d words · %d due", q.totalInScope, #q.dueWords),
            callback = function()
                Study:startSession(plugin, { type = "book", book = b.name })
            end,
        }
    end

    show_menu(_("MoCi · Study by Book"), items)
end

return Clusters
