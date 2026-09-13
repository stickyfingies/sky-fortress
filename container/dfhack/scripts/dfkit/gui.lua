--@ module = true
-- dfkit/gui -- drive Dwarf Fortress's own interface from a headless session.
--
-- Most of what DF can do is only reachable through its GUI, and DFHack's own
-- helpers for those flows are interactive. This is the shared layer: read the
-- screen as text, find labelled controls, click them, and wait for the game to
-- respond. Wrappers for individual screens (trade, stocks, nobles...) are built
-- on top of it.
--
-- IMPORTANT: drive the interface, do not poke its fields. Setting a flag like
-- `depot.trade_flags.trader_requested` directly leaves the game inconsistent -
-- the flag reads true and no job is ever created. Clicking the button runs the
-- game's own code and actually schedules the work.

local CP437 = {[179]='|',[186]='|',[196]='-',[205]='=',[218]='+',[191]='+',[192]='+',
    [217]='+',[201]='+',[187]='+',[200]='+',[188]='+',[195]='+',[180]='+',[194]='+',
    [193]='+',[197]='+',[204]='+',[185]='+',[203]='+',[202]='+',[206]='+',[176]=':',
    [177]=':',[178]='#',[219]='#',[26]='>',[27]='<',[24]='^',[25]='v',[254]='*'}

-- The whole visible interface, one string per row.
-- One CP437 byte as a UTF-8 character. Shared so the screen dumper and the
-- text reader agree on what a tile actually looks like.
function glyph(ch)
    if ch >= 32 and ch <= 126 then return string.char(ch) end
    return CP437[ch] or ' '
end

function screen()
    local w, h = dfhack.screen.getWindowSize()
    local rows = {}
    for y = 0, h - 1 do
        local line = {}
        for x = 0, w - 1 do
            local ok, pen = pcall(dfhack.screen.readTile, x, y)
            local ch = (ok and pen and pen.ch) or 32
            line[#line + 1] = (ch >= 32 and ch <= 126) and string.char(ch)
                              or (CP437[ch] or ' ')
        end
        rows[#rows + 1] = (table.concat(line):gsub('%s+$', ''))
    end
    return rows
end

function focus()
    return table.concat(dfhack.gui.getCurFocus(true), ' | ')
end

-- Click a screen cell. The game reads gps.mouse_* when the key is fed, so the
-- position must be set first; simulated hover does nothing (DF reads real SDL
-- events for hover, so there is no preview to rely on).
function click(x, y)
    local gps, en = df.global.gps, df.global.enabler
    gps.mouse_x, gps.mouse_y = x, y
    gps.precise_mouse_x = x * gps.tile_pixel_x
    gps.precise_mouse_y = y * gps.tile_pixel_y
    en.mouse_lbut, en.mouse_lbut_down = 1, 1
    require('gui').simulateInput(dfhack.gui.getCurViewscreen(), '_MOUSE_L')
    en.mouse_lbut, en.mouse_lbut_down, en.mouse_lbut_lift = 0, 0, 0
end

-- Click wherever the cursor already is, WITHOUT touching gps.mouse_*.
--
-- This is half of how an embark gets placed (JOURNAL 41). DF draws the embark
-- rectangle under the real cursor, so the cursor has to be moved for real -
-- `xdotool mousemove` on the virtual display - and then clicked without
-- overwriting the position DF just read. `click(x, y)` sets gps.mouse_* itself
-- and so would undo the hover.
function click_here()
    local en = df.global.enabler
    en.mouse_lbut, en.mouse_lbut_down = 1, 1
    require('gui').simulateInput(dfhack.gui.getCurViewscreen(), '_MOUSE_L')
    en.mouse_lbut, en.mouse_lbut_down, en.mouse_lbut_lift = 0, 0, 0
end

-- Move the cursor WITHOUT clicking, so DF's own logic() pass can register the
-- hover before a click arrives. `click` sets the position and fires in the same
-- frame; a handler that acts on the hover-tracked tile rather than on the click
-- coordinates would therefore see a stale tile. Call hover(), let a frame pass,
-- then click.
function hover(x, y)
    local gps = df.global.gps
    gps.mouse_x, gps.mouse_y = x, y
    gps.precise_mouse_x = x * gps.tile_pixel_x
    gps.precise_mouse_y = y * gps.tile_pixel_y
end

-- Click variants, for screens where the plain one does nothing.
--
-- `click` sends a press and clears the button in the same frame. That is enough
-- for buttons everywhere tried so far, but not for the world map on
-- `choose_start_site`, where placing an embark never registers (JOURNAL 41).
-- These exist to tell those cases apart:
--
--   press/release  a real two-frame click - press, let a frame pass, release
--   click_lift     press and release in one frame, with mouse_lbut_lift set
--
-- Call press(), then release() on a LATER invocation: one frame per script run.
function press(x, y)
    local gps, en = df.global.gps, df.global.enabler
    gps.mouse_x, gps.mouse_y = x, y
    gps.precise_mouse_x = x * gps.tile_pixel_x
    gps.precise_mouse_y = y * gps.tile_pixel_y
    en.mouse_lbut, en.mouse_lbut_down = 1, 1
    require('gui').simulateInput(dfhack.gui.getCurViewscreen(), '_MOUSE_L')
end

function release(x, y)
    local gps, en = df.global.gps, df.global.enabler
    if x then
        gps.mouse_x, gps.mouse_y = x, y
        gps.precise_mouse_x = x * gps.tile_pixel_x
        gps.precise_mouse_y = y * gps.tile_pixel_y
    end
    en.mouse_lbut_down = 0
    en.mouse_lbut_lift = 1
    require('gui').simulateInput(dfhack.gui.getCurViewscreen(), '_MOUSE_L')
    en.mouse_lbut, en.mouse_lbut_lift = 0, 0
end

function click_lift(x, y)
    local gps, en = df.global.gps, df.global.enabler
    gps.mouse_x, gps.mouse_y = x, y
    gps.precise_mouse_x = x * gps.tile_pixel_x
    gps.precise_mouse_y = y * gps.tile_pixel_y
    en.mouse_lbut, en.mouse_lbut_down, en.mouse_lbut_lift = 1, 1, 1
    require('gui').simulateInput(dfhack.gui.getCurViewscreen(), '_MOUSE_L')
    en.mouse_lbut, en.mouse_lbut_down, en.mouse_lbut_lift = 0, 0, 0
end

-- Bring a world position into view, then click it. Map origin is (0,0), so a
-- world tile sits at (x - window_x, y - window_y).
function click_tile(x, y, z)
    dfhack.gui.revealInDwarfmodeMap(xyz2pos(x, y, z), true, true)
    click(x - df.global.window_x, y - df.global.window_y)
end

-- Find a labelled control. Returns centre x, row y, and the row text.
-- Matching is literal and takes the FIRST occurrence in row order, so anchor
-- ambiguous labels ("| Trade |" rather than "Trade") - hint text elsewhere on
-- screen will otherwise win.
-- A row that reads EXACTLY the label beats a row that merely contains it.
--
-- DF 53 draws a depot's controls as bare text with no pipes: the button is a row
-- reading "Trade", and the sheet's TITLE row reads "Trade Depot" nine rows
-- above it. A plain substring search returns the title every single time, so
-- the press landed on a heading. The old code anchored on the literal "| Trade"
-- to dodge exactly that, and this version renders no pipes at all, so it
-- matched nothing instead. Measured on a live depot sheet.
function find(label)
    local rows = screen()
    for y, r in ipairs(rows) do
        if r:gsub('^%s+', ''):gsub('%s+$', '') == label then
            local s = r:find(label, 1, true)
            return (s - 1) + math.floor(#label / 2), y - 1, r
        end
    end
    for y, r in ipairs(rows) do
        local s = r:find(label, 1, true)
        if s then
            return (s - 1) + math.floor(#label / 2), y - 1, r
        end
    end
end

function click_label(label)
    local x, y = find(label)
    if not x then return false end
    click(x, y)
    return true
end

-- Poll until the interface focus matches, so callers never race the game.
function wait_focus(pattern, tries)
    for _ = 1, (tries or 20) do
        if focus():find(pattern) then return true end
        dfhack.timeout(1, 'frames', function() end)
    end
    return focus():find(pattern) and true or false
end

-- Everything on screen that looks like a clickable control, for discovering a
-- flow you have not scripted yet.
function buttons()
    local out, seen = {}, {}
    for _, r in ipairs(screen()) do
        for label in r:gmatch('|%s*([%a][%w%s/%-\',%.%+]-)%s*|') do
            local t = label:gsub('^%s+', ''):gsub('%s+$', '')
            if #t >= 3 and #t <= 40 and not seen[t] then
                seen[t] = true
                out[#out + 1] = t
            end
        end
    end
    return out
end

-- ---------------------------------------------------------------------------
-- Verified interaction.
--
-- The hard-won lesson: a click that does nothing looks exactly like a click
-- that worked. Worse, the label and its control are usually NOT the same cell -
-- the Broker row reads "| Broker  |+ |   VACANT   |+ |" and only the "+" at a
-- specific column does anything. Clicking the word "Broker", or "VACANT", is
-- silently inert. So: click, then prove the interface changed, and if it did
-- not, try the other controls on that row before reporting failure.
-- ---------------------------------------------------------------------------

-- A cheap fingerprint of what is on screen, to detect whether anything changed.
function snapshot()
    local rows = screen()
    return focus() .. '\0' .. table.concat(rows, '\n')
end

-- Click and report whether the interface actually responded.
function click_verified(x, y, settle)
    local before = snapshot()
    click(x, y)
    for _ = 1, (settle or 12) do
        dfhack.timeout(1, 'frames', function() end)
        if snapshot() ~= before then return true end
    end
    return false
end

-- The panel the label is drawn inside, as a column range.
--
-- DF 53 draws its menus as boxes ON TOP OF the live map, and the map is full of
-- the same characters this scans for. Without this bound, a label on row 25 of
-- the fortress options menu produced candidates at columns 111, 114 and 117 --
-- the `X::X::X:` of the terrain BEHIND the panel. Those are not controls; they
-- are the map, and clicking them closes the player's menu. Measured, not
-- guessed: `dfk gui click "Save and return to title menu"` pressed all three.
local function panel_span(row, from, to)
    local left, right = 1, #row
    for x = from - 1, 1, -1 do
        local c = row:sub(x, x)
        if c == '|' or c == '+' then left = x; break end
    end
    for x = to + 1, #row do
        local c = row:sub(x, x)
        if c == '|' or c == '+' then right = x; break end
    end
    return left, right
end

-- Candidate control cells on a row, best-first. Screen-edge borders are
-- excluded: clicking column 0 hit the window frame and opened an unrelated
-- alert, which "something changed" happily reported as success. Candidates
-- outside the label's own panel are excluded for the stronger reason above:
-- they are not merely unhelpful, they are presses into somebody else's game.
local function row_targets(row, label_x, lo, hi)
    local w = dfhack.screen.getWindowSize()
    local t, seen = {}, {}
    local function add(x)
        if x and x >= 2 and x <= w - 3 and x >= lo and x <= hi
           and not seen[x] then seen[x] = true; t[#t + 1] = x end
    end
    add(label_x)
    for x = lo, hi do
        local c = row:sub(x, x)
        if c == '+' or c == 'x' or c == 'X' then add(x - 1) end
    end
    for s2 in row:gmatch('()%u%u%u+') do add(s2 - 1) end
    return t
end

-- Activate the control belonging to `label`.
--
-- opts.expect  : focus pattern that must hold afterwards
-- opts.verify  : function returning true when the intended thing really happened
--
-- Without one of those, this can only report that the interface reacted - which
-- is NOT the same as it having done what you wanted. Pass a check whenever the
-- outcome matters. If a click produces an unexpected screen (an alert, a help
-- popup), it is backed out with Esc and the next candidate is tried.
function activate(label, opts)
    opts = opts or {}
    local rows = screen()
    -- Exact rows first, for the reason written above find(): the control reads
    -- "Trade" and the title reads "Trade Depot", and pressing the title does
    -- nothing while looking exactly like a press that missed.
    local order, seen = {}, {}
    local function consider(y)
        if not seen[y] then seen[y] = true; order[#order + 1] = y end
    end
    for y, r in ipairs(rows) do
        if r:gsub('^%s+', ''):gsub('%s+$', '') == label then consider(y) end
    end
    for y, r in ipairs(rows) do
        if r:find(label, 1, true) then consider(y) end
    end
    for _, y in ipairs(order) do
        local r = rows[y]
        local s = r:find(label, 1, true)
        if s then
            local label_x = (s - 1) + math.floor(#label / 2)
            local lo, hi = panel_span(r, s, s + #label - 1)
            local start_focus = focus()
            local tried = {}
            for _, x in ipairs(row_targets(r, label_x, lo, hi)) do
                tried[#tried + 1] = tostring(x)
                -- A control that flips a FLAG changes neither the focus nor any
                -- rendered row, and the tile buffer cannot refresh mid-script
                -- anyway (see the NOTE below), so click_verified() calls every
                -- such press a miss. It did: "Broker requested at depot" was
                -- reported as not landing while trade_flags.trader_requested had
                -- already gone true in the SAME invocation. Measured. When the
                -- caller can say what success looks like, ask THAT instead of
                -- asking a screen that is not allowed to answer.
                local reacted
                if opts.verify then
                    click(x, y - 1)
                    reacted = true
                else
                    reacted = click_verified(x, y - 1)
                end
                if reacted then
                    local ok = true
                    if opts.verify then ok = opts.verify() and true or false
                    elseif opts.expect then ok = focus():find(opts.expect) and true or false end
                    if ok then
                        return true, string.format('activated "%s" at %d,%d', label, x, y - 1)
                    end
                    -- wrong thing happened: back out of whatever appeared
                    if focus() ~= start_focus then
                        require('gui').simulateInput(dfhack.gui.getCurViewscreen(),
                                                     df.interface_key.LEAVESCREEN)
                        for _ = 1, 6 do dfhack.timeout(1, 'frames', function() end) end
                    end
                end
            end
            -- CAREFUL WITH THIS MESSAGE. It used to say the control "produced
            -- no result", which is more than this can know: the only signal
            -- available inside one invocation is focus() (see the NOTE below
            -- -- the tile buffer does not refresh mid-script), and DF 53's
            -- panel menus change the PANEL without changing the viewscreen. A
            -- press that opened a submenu therefore reads exactly like a press
            -- that hit nothing, and the agent was told its click had not landed
            -- when it had. Say what was actually observed and send the caller
            -- to look for themselves.
            return false, string.format(
                'clicked "%s" on row %d at column(s) %s and the viewscreen did not change. '
                .. 'That is all this can see in one frame: if the control opened a panel '
                .. 'rather than a screen, it DID take. Read `dfk gui screen` before '
                .. 'pressing anything else. Row: [%s]',
                label, y - 1, table.concat(tried, ','), r:sub(1, 70))
        end
    end
    return false, string.format('no control labelled "%s" on this screen (focus %s)', label, focus())
end

-- NOTE: multi-step flows CANNOT live here. A DFHack script runs to completion
-- inside a single frame, so `dfhack.timeout(...,"frames",...)` never yields and
-- the rendered tile buffer never refreshes mid-script. Screen content read after
-- a click in the same invocation is STALE. Sequence flows from the shell, one
-- invocation per step (see `dfk gui flow`). Only `focus()` updates immediately,
-- which is why verification prefers it.

-- Announcements, help popups and alerts appear unbidden while the game runs and
-- sit on top of whatever you were doing, so the next click finds nothing. Clear
-- them before interacting. This is the single most common reason a scripted
-- flow falls over midway.
function dismiss_overlays()
    local cleared = 0
    for _ = 1, 4 do
        local f = focus()
        if f:find('AnnouncementAlert') or f:find('/Help')
           or f:find('Announcement') or f:find('MessageBox') then
            require('gui').simulateInput(dfhack.gui.getCurViewscreen(),
                                         df.interface_key.LEAVESCREEN)
            cleared = cleared + 1
        else
            break
        end
    end
    return cleared
end

-- SELECT a building. Not by clicking the map, because that does not work.
--
-- A synthesised map click selects NOTHING in this DF. The same mechanism works
-- on interface widgets -- `gui click Stocks` moves the focus from
-- dwarfmode/Default to dwarfmode/Stocks, measured -- and on a map tile it does
-- nothing at all: view_sheets.open stays false, the focus stays
-- dwarfmode/Default, and this function used to return `clicked 93,104` and
-- `true`. An agent was told its depot was open every time it asked, for as long
-- as the verb has existed, and `dfk trade` has never once reached a caravan.
--
-- What DF does when a player clicks a building is open the BUILDING view sheet,
-- and that panel is writable. Setting it renders the real sheet and reports
-- dwarfmode/ViewSheets/BUILDING/TradeDepot/Items -- exactly what the focus gate
-- in `dfk trade open` was always waiting for.
--
-- A happy side effect: the old version stepped around tiles with units on them,
-- because a unit takes click priority over the building under it. Four dwarves
-- once died inside the trade depot, every tile read as occupied, and the depot
-- became unclickable. Nothing is clicked now, so that cannot happen again.
function select_building(bld)
    if not bld then return false, 'no building given' end
    local sheets = df.global.game.main_interface.view_sheets
    -- Keep the camera on it. A player is watching this screen, and a sheet for
    -- something off-screen is disorienting.
    dfhack.gui.revealInDwarfmodeMap(
        xyz2pos(math.floor((bld.x1 + bld.x2) / 2),
                math.floor((bld.y1 + bld.y2) / 2), bld.z), true, true)
    sheets.open = true
    sheets.active_sheet = df.view_sheet_type.BUILDING
    sheets.viewing_bldid = bld.id
    sheets.active_id = bld.id
    return true, string.format('selected building %d', bld.id)
end

-- The old name. Three callers use it and the INTENT never changed, only the
-- mechanism, so they keep working and get a thing that actually selects.
function click_building(bld)
    return select_building(bld)
end
