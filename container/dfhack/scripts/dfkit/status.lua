-- Fortress overview in plain English.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local d = u.gamedate()
local cits = u.citizens()

print('DATE: ' .. d.text)
print('FORTRESS: ' .. dfhack.translation.translateName(df.global.world.world_data.active_site[0].name, true))
print('POPULATION: ' .. #cits .. ' dwarves')
print('PAUSED: ' .. tostring(df.global.pause_state))

-- Food and drink on hand. Items flagged `trader` belong to a visiting caravan
-- and are NOT the fortress's: counting them once reported 183 food / 25 drink
-- during a famine in which the fort actually held 28 food and no drink at all.
local food, drink, seeds = 0, 0, 0
local tfood, tdrink = 0, 0
for _, it in ipairs(df.global.world.items.all) do
    if not it.flags.dead_dwarf and not it.flags.garbage_collect then
        local t = it:getType()
        local n = it:getStackSize()
        local isfood = (t == df.item_type.PLANT or t == df.item_type.FISH
                        or t == df.item_type.CHEESE or t == df.item_type.MEAT)
        if it.flags.trader then
            if isfood then tfood = tfood + n
            elseif t == df.item_type.DRINK then tdrink = tdrink + n end
        elseif isfood then food = food + n
        elseif t == df.item_type.DRINK then drink = drink + n
        elseif t == df.item_type.SEEDS then seeds = seeds + n end
    end
end
print('FOOD: ' .. food .. '   DRINK: ' .. drink .. '   SEEDS: ' .. seeds)
if drink == 0 then
    print('  !! NO ALCOHOL. Dwarves will drink water and grow unhappy.')
end
-- `flags.trader` does NOT mean "a merchant owns this". It is also set on the
-- fortress's OWN goods once they are marked for trade at a depot - and marked
-- goods are invisible to the dwarves, so a fort can starve beside its own
-- larder. That is not hypothetical: 276 marked items here made every brew job
-- fail with "Needs empty food storage barrel" while the stockpiles looked full,
-- and this line cheerfully reported them as a caravan's cargo. See JOURNAL 51.
if tfood + tdrink > 0 then
    local visiting = false
    local ok, cs = pcall(function() return df.global.plotinfo.caravans end)
    if ok then
        for _, c in ipairs(cs) do
            if c.time_remaining and c.time_remaining > 0 then visiting = true end
        end
    end
    if visiting then
        print('  ' .. tfood .. ' food and ' .. tdrink .. ' drink are flagged for trade.')
        print('  A caravan is here, so some of that may be theirs - but anything of')
        print('  YOURS that is marked cannot be eaten or brewed until you unmark it.')
    else
        print('  !! ' .. tfood .. ' food and ' .. tdrink .. ' drink of YOURS are still')
        print('  marked for trade with no caravan here. Your dwarves cannot touch them.')
        print('  Unmark them or they are as good as gone.')
    end
end

-- wounded / unhappy
local hurt, unhappy = 0, 0
for _, c in ipairs(cits) do
    if u.is_hurt(c) then hurt = hurt + 1 end
    local st = c.status and c.status.current_soul
    if st and st.personality and st.personality.stress and st.personality.stress > 50000 then
        unhappy = unhappy + 1
    end
end
print('HURT: ' .. hurt .. '   HIGHLY STRESSED: ' .. unhappy)
-- isCitizen() returns FALSE for corpses, so counting dead citizens with it
-- reports zero while your dwarves lie dead on the floor. Match on civilisation
-- and race instead, which survives death.
local dead_cit, dead_other = 0, 0
local my_civ = df.global.plotinfo.civ_id
for _, x in ipairs(df.global.world.units.all) do
    if not dfhack.units.isAlive(x) then
        if x.civ_id == my_civ and dfhack.units.isDwarf(x) then dead_cit = dead_cit + 1
        else dead_other = dead_other + 1 end
    end
end
print('DWARVES WHO HAVE DIED: ' .. dead_cit)
if dead_cit > 0 then
    local st = df.global.world.status
    local shown = 0
    for i = #st.reports - 1, math.max(#st.reports - 200, 0), -1 do
        local t = tostring(st.reports[i].text):gsub('%[C:%d+:%d+:%d+%]', '')
        if t:find('found dead') or t:find('has died') then
            print('  ' .. t:sub(1, 90))
            shown = shown + 1
            if shown >= 5 then break end
        end
    end
end
print('DEAD ANIMALS LYING AROUND: ' .. dead_other .. ' (wildlife, not your dwarves)')
print('CREATURES ON MAP: ' .. #df.global.world.units.active .. ' (includes wildlife)')
