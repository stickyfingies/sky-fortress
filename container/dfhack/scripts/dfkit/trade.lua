-- trade [status|open|request|goods] -- drive the trade depot interface.
--
-- Trading has no command-line path in DF or DFHack: buying happens on the trade
-- screen. This wraps that screen through dfkit/gui, so a headless session can
-- reach it the way a player would.
local gui = reqscript('dfkit/gui')
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local args = {...}
local action = args[1] or 'status'

local depot
for _, b in ipairs(df.global.world.buildings.all) do
    if b:getType() == df.building_type.TradeDepot and b.construction_stage == 3 then
        depot = b
        break
    end
end
if not depot then
    print('DFKIT-ERROR: no finished trade depot. Build one (`dfk build depot`) and')
    print('  let the dwarves actually construct it before trading.')
    return
end

local function open_depot()
    gui.click_tile(depot.x1, depot.y1, depot.z)
    return gui.wait_focus('TradeDepot', 20)
end

-- Why can we not trade right now? Answer from the world, not from the screen.
local function blockers()
    local out = {}
    if #df.global.plotinfo.caravans == 0 then
        out[#out + 1] = 'no caravan is on the map'
    else
        for _, c in ipairs(df.global.plotinfo.caravans) do
            if c.trade_state == 0 then out[#out + 1] = 'the caravan has not reached the depot yet' end
        end
    end
    local at = 0
    for _, unit in ipairs(df.global.world.units.active) do
        if dfhack.units.isCitizen(unit) and unit.pos.z == depot.z
           and unit.pos.x >= depot.x1 - 1 and unit.pos.x <= depot.x2 + 1
           and unit.pos.y >= depot.y1 - 1 and unit.pos.y <= depot.y2 + 1 then at = at + 1 end
    end
    if at == 0 then
        out[#out + 1] = 'no dwarf is standing at the depot (the Trade button stays inert until one is)'
    end
    return out, at
end

if action == 'status' then
    print(string.format('DEPOT: %d,%d,%d (built)', depot.x1, depot.y1, depot.z))
    print('trader requested: ' .. tostring(depot.trade_flags.trader_requested))
    print('anyone may trade: ' .. tostring(depot.trade_flags.anyone_can_trade))
    print('caravans on map: ' .. #df.global.plotinfo.caravans)
    for i, c in ipairs(df.global.plotinfo.caravans) do
        print(string.format('  caravan %d: trade_state=%d, %d ticks before it leaves',
              i, c.trade_state, c.time_remaining))
    end
    local b, at = blockers()
    print('dwarves at the depot: ' .. at)
    if #b == 0 then print('READY TO TRADE: run `dfk trade open`')
    else
        print('NOT READY:')
        for _, why in ipairs(b) do print('  - ' .. why) end
    end
    return
end

if action == 'request' then
    -- Click the button rather than setting trade_flags directly: a direct write
    -- makes the flag read true while no dwarf is ever dispatched.
    if not open_depot() then print('DFKIT-ERROR: could not open the depot interface') return end
    if gui.click_label('Broker requested at depot') then
        print('Asked for a broker at the depot.')
        print('Give them time to walk there (`dfk run 5`), then `dfk trade status`.')
    else
        print('DFKIT-ERROR: no "Broker requested at depot" control on screen')
        print('visible controls: ' .. table.concat(gui.buttons(), ', '))
    end
    return
end

if action == 'goods' then
    if not open_depot() then print('DFKIT-ERROR: could not open the depot interface') return end
    if gui.click_label('Move goods to/from depot') then
        print('Opened the goods-selection screen; focus is now: ' .. gui.focus())
    else
        print('DFKIT-ERROR: no goods control on screen')
    end
    return
end

if action == 'open' then
    local b = blockers()
    if #b > 0 then
        print('DFKIT-ERROR: cannot trade yet:')
        for _, why in ipairs(b) do print('  - ' .. why) end
        return
    end
    if not open_depot() then print('DFKIT-ERROR: could not open the depot interface') return end
    if not gui.click_label('| Trade') then
        print('DFKIT-ERROR: no Trade control on the depot screen')
        print('visible controls: ' .. table.concat(gui.buttons(), ', '))
        return
    end
    if df.global.game.main_interface.trade.open then
        print('TRADE SCREEN OPEN. Merchant goods are on one side, yours on the other.')
    else
        print('DFKIT-ERROR: clicked Trade but the screen did not open.')
        print('  Usually this means no dwarf is at the depot yet.')
    end
    return
end

print('DFKIT-ERROR: usage: dfk trade [status|request|open|goods]')
