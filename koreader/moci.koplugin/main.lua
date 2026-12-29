--[[
MoCi Chinese Vocab — Native KOReader Plugin (main.lua)

Works in BOTH FileManager and Reader views (`is_doc_only = false`).
Registers:
  - Tools -> MoCi Chinese Vocab submenu
  - Dispatcher actions (`moci_study`, `moci_sync`, `moci_download_digest`)
    for 1-tap Kobo gestures!
--]]

local ConfirmBox = require("ui/widget/confirmbox")
local Dispatcher = require("dispatcher")
local InfoMessage = require("ui/widget/infomessage")
local MultiInputDialog = require("ui/widget/multiinputdialog")
local NetworkMgr = require("ui/network/manager")
local ReaderUI = require("apps/reader/readerui")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local _ = require("gettext")

local Clusters = require("moci_clusters")
local Core = require("moci_core")
local Study = require("moci_study")
local Sync = require("moci_sync")

local MoCi = WidgetContainer:extend{
    name = "moci",
    is_doc_only = false,
}

function MoCi:init()
    self:onDispatcherRegisterActions()
    if self.ui and self.ui.menu then
        self.ui.menu:registerToMainMenu(self)
    end
end

function MoCi:onDispatcherRegisterActions()
    Dispatcher:registerAction("moci_study", {
        category = "none",
        event = "MoCiStudy",
        title = _("MoCi: Study Priority Queue"),
        general = true,
    })
    Dispatcher:registerAction("moci_sync", {
        category = "none",
        event = "MoCiSync",
        title = _("MoCi: Sync with Server"),
        general = true,
    })
    Dispatcher:registerAction("moci_download_digest", {
        category = "none",
        event = "MoCiDownloadDigest",
        title = _("MoCi: Download Study Digest EPUB"),
        general = true,
    })
end

function MoCi:addToMainMenu(menu_items)
    menu_items.moci = {
        text = _("MoCi Chinese Vocab"),
        sorting_hint = "tools",
        sub_item_table = {
            {
                text_func = function()
                    local cache = Sync:loadCache()
                    if cache and cache.dataset and cache.dataset.words then
                        local q = Core.buildStudyQueue(
                            cache.dataset,
                            cache.srs and cache.srs.cards or {},
                            { type = "recommended" },
                            { now = os.time() * 1000, dailyNewCap = 0 }
                        )
                        return string.format(_("Study Now (Priority Queue · %d due)"), #q.dueWords)
                    end
                    return _("Study Now (Priority Queue)")
                end,
                callback = function()
                    self:onMoCiStudy()
                end,
            },
            {
                text = _("Browse Clusters & Tiers"),
                callback = function()
                    Clusters:showBrowser(self)
                end,
            },
            {
                text_func = function()
                    local pending = Sync:loadPendingReviews()
                    if #pending > 0 then
                        return string.format(_("Sync with MoCi Server (%d pending)"), #pending)
                    end
                    return _("Sync with MoCi Server")
                end,
                callback = function()
                    self:onMoCiSync()
                end,
            },
            {
                text = _("Download Study Digest EPUB"),
                callback = function()
                    self:onMoCiDownloadDigest()
                end,
            },
            {
                text = _("Settings"),
                callback = function()
                    self:showSettingsDialog()
                end,
            },
        },
    }
end

-- ---------------------------------------------------------------------------
-- Dispatcher / Menu Action Handlers
-- ---------------------------------------------------------------------------

function MoCi:onMoCiStudy()
    Study:startSession(self, { type = "recommended" })
end

function MoCi:onMoCiSync()
    local cfg = Sync:getConfig()
    if cfg.server_url == "" then
        UIManager:show(InfoMessage:new{
            text = _("Please configure your MoCi Server URL and Bearer Token in Settings first."),
            timeout = 4,
        })
        self:showSettingsDialog()
        return
    end

    NetworkMgr:runWhenOnline(function()
        local progress = InfoMessage:new{
            text = _("Syncing with MoCi server…"),
        }
        UIManager:show(progress)
        UIManager:forceRePaint()

        UIManager:scheduleIn(0.1, function()
            local ok, msg = Sync:syncAll()
            UIManager:close(progress)
            UIManager:show(InfoMessage:new{
                text = msg,
                timeout = ok and 5 or 8,
            })
        end)
    end)
end

function MoCi:onMoCiDownloadDigest(opts)
    local cfg = Sync:getConfig()
    if cfg.server_url == "" then
        UIManager:show(InfoMessage:new{
            text = _("Please configure your MoCi Server URL and Bearer Token in Settings first."),
            timeout = 4,
        })
        self:showSettingsDialog()
        return
    end

    local digest_opts = type(opts) == "table" and opts or { scope = "due_and_next", limit = 25 }

    NetworkMgr:runWhenOnline(function()
        local progress = InfoMessage:new{
            text = _("Downloading Study Digest EPUB…"),
        }
        UIManager:show(progress)
        UIManager:forceRePaint()

        UIManager:scheduleIn(0.1, function()
            local ok, path_or_err, filename = Sync:downloadDigestEpub(digest_opts)
            UIManager:close(progress)
            if not ok then
                UIManager:show(InfoMessage:new{
                    text = path_or_err,
                    timeout = 8,
                })
                return
            end

            UIManager:show(ConfirmBox:new{
                text = string.format(
                    _("Study Digest EPUB saved:\n%s\n\nOpen it now in KOReader?"),
                    filename or path_or_err
                ),
                ok_text = _("Open Now"),
                cancel_text = _("Later"),
                ok_callback = function()
                    ReaderUI:showReader(path_or_err)
                end,
            })
        end)
    end)
end

-- ---------------------------------------------------------------------------
-- Settings Dialog (`MultiInputDialog`)
-- ---------------------------------------------------------------------------

function MoCi:showSettingsDialog()
    local cfg = Sync:getConfig()
    local dialog
    dialog = MultiInputDialog:new{
        title = _("MoCi Server Settings"),
        fields = {
            {
                description = _("Server URL (e.g. https://moci.example.com)"),
                text = cfg.server_url,
                hint = _("https://your-moci-server"),
            },
            {
                description = _("Bearer Token (from backend.cli create-token)"),
                text = cfg.api_token,
                hint = _("Paste API token"),
            },
            {
                description = _("Daily New Card Cap (0 = unlimited)"),
                input_type = "number",
                text = tostring(cfg.daily_new_cap),
                hint = "15",
            },
            {
                description = _("Study Digest EPUB Folder"),
                text = cfg.digest_dir,
                hint = Sync:getDefaultDigestDir(),
            },
        },
        buttons = {
            {
                {
                    text = _("Cancel"),
                    id = "close",
                    callback = function()
                        UIManager:close(dialog)
                    end,
                },
                {
                    text = _("Save"),
                    is_enter_default = true,
                    callback = function()
                        local fields = dialog:getFields()
                        local new_url = fields[1] or ""
                        local new_token = fields[2] or ""
                        local new_cap = tonumber(fields[3]) or cfg.daily_new_cap
                        local new_dir = fields[4] or ""

                        Sync:saveConfig({
                            server_url = new_url,
                            api_token = new_token,
                            daily_new_cap = new_cap,
                            digest_dir = new_dir,
                        })
                        UIManager:close(dialog)
                        UIManager:show(InfoMessage:new{
                            text = _("MoCi settings saved."),
                            timeout = 2,
                        })
                    end,
                },
            },
        },
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

return MoCi
