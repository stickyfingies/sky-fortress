-- One step of loading a save, by folder name. Call repeatedly until it says
-- LOADED; `dfk load` does that looping.
--
-- Two findings shape this (JOURNAL 40):
--
-- 1. DF 53.16's title screen is MOUSE-DRIVEN. `simulateInput` and `feed_key`
--    with interface keys are accepted and do nothing at all - `selected` does
--    not move, SELECT does not descend. Clicking the drawn label works. This is
--    the deeper reason DFHack's `load-save` cannot work here; its missing struct
--    fields are only the surface.
-- 2. One frame per script invocation, so each click needs its own call - hence
--    "step", not "load".
--
-- The screen is read for the folder name rather than trusting an index: the
-- title screen sorts by last-played, so position moves under you.
local g = reqscript('dfkit/gui')
local args = {...}
local want  = args[1] or ''
local world = args[2] or ''
if want == '' then qerror('usage: dfkit/loadstep <save folder> [world name]') end

if dfhack.isMapLoaded() then print('LOADED') return end

local t = dfhack.gui.getViewscreenByType(df.viewscreen_titlest, 0)
if not t then print('BUSY') return end          -- mid-load; DF blocks the loop

local rows = g.screen()

-- Both list screens draw the entry on one row and "Folder: <name>" on the
-- border row beneath it, so find the folder and click the row above.
local function click_entry_for(folder)
    for y, line in ipairs(rows) do
        local at = line:find('Folder: ' .. folder, 1, true)
        if at and y > 1 then
            g.click(at + 4, y - 2)              -- row above, inside the box
            return true
        end
    end
    return false
end

if t.mode == 0 then
    for y, line in ipairs(rows) do
        local s, e = line:find('Continue active game', 1, true)
        if s then
            g.click(math.floor((s + e) / 2) - 1, y - 1)
            print('STEP continue')
            return
        end
    end
    print('NOCONTINUE: no saves for this instance to continue')
elseif t.mode == 2 then
    -- This screen lists WORLDS, not saves: several fortresses can share one
    -- world, and then the row's "Folder:" names only one of them. Match the
    -- world; the folder is matched on the next screen.
    local hit = false
    if world ~= '' then
        for y, line in ipairs(rows) do
            local at = line:find('World: ' .. world, 1, true)
            if at then g.click(at + 8, y - 1); hit = true; break end
        end
    end
    if not hit then hit = click_entry_for(want) end   -- single-save world
    if hit then print('STEP world') else
        print('NOTFOUND: no world on screen named ' .. (world ~= '' and world or want)) end
elseif t.mode == 3 then
    if click_entry_for(want) then print('STEP game') else
        print('NOTFOUND: no save on screen with folder ' .. want) end
else
    print('WAIT mode=' .. tostring(t.mode))
end
