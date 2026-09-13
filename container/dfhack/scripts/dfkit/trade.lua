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
    -- NOT click_tile: a synthesised map click selects nothing in this DF, so
    -- this waited out all 20 tries on dwarfmode/Default and every action below
    -- it reported "could not open the depot interface".
    gui.select_building(depot)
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
    local at, trading = 0, 0
    for _, unit in ipairs(df.global.world.units.active) do
        if dfhack.units.isCitizen(unit) and unit.pos.z == depot.z
           and unit.pos.x >= depot.x1 - 1 and unit.pos.x <= depot.x2 + 1
           and unit.pos.y >= depot.y1 - 1 and unit.pos.y <= depot.y2 + 1 then
            at = at + 1
            local job = unit.job.current_job
            if job and job.job_type == df.job_type.TradeAtDepot then trading = trading + 1 end
        end
    end
    -- STANDING THERE IS NOT ENOUGH, and this used to ask only about standing.
    -- Measured: two dwarves on the depot tiles with `job=no job` left the Trade
    -- button inert, DF drew "You do not have a broker." on the sheet, and this
    -- function cheerfully printed READY TO TRADE. The button armed the instant
    -- one of them picked up TradeAtDepot. Proximity was the wrong question.
    if trading == 0 then
        if at > 0 then
            out[#out + 1] = string.format(
                '%d dwarf/dwarves stand at the depot but none is on a trading job '
                .. '(`dfk trade request`, then `dfk run 5` to let them walk there)', at)
        else
            out[#out + 1] = 'no dwarf is standing at the depot (the Trade button stays inert until one is)'
        end
    end
    return out, at, trading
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
    local b, at, trading = blockers()
    print(string.format('dwarves at the depot: %d (on a trading job: %d)', at, trading))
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
    -- Verify on the FLAG and not on the screen. This control changes no
    -- rendered row and no focus, so a screen-based check reports a press that
    -- worked as a press that missed -- which is how this verb told an agent it
    -- had failed while the broker had in fact been requested.
    if gui.activate('Broker requested at depot',
                    {verify = function() return depot.trade_flags.trader_requested end}) then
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
    -- "Trade" and not "| Trade": this DF renders the depot's controls without
    -- pipes, so the anchored form matched no row at all. find() prefers a row
    -- reading exactly this over the "Trade Depot" title above it.
    if not gui.click_label('Trade') then
        print('DFKIT-ERROR: no Trade control on the depot screen')
        print('visible controls: ' .. table.concat(gui.buttons(), ', '))
        return
    end
    if df.global.game.main_interface.trade.open then
        print('TRADE SCREEN OPEN. Merchant goods are on one side, yours on the other.')
    else
        -- Do not guess the reason. This line used to say "usually this means no
        -- dwarf is at the depot yet" and said it while TWO dwarves stood on the
        -- depot -- DF had written its own reason, "You do not have a broker.",
        -- on the sheet at the time. The game answers this question; read it.
        print('DFKIT-ERROR: clicked Trade but the screen did not open.')
        print('  DF draws its own reason on the depot sheet (e.g. "You do not have')
        print('  a broker."). Run `dfk gui screen` to read it.')
    end
    return
end

print('DFKIT-ERROR: usage: dfk trade [status|request|open|goods]')
