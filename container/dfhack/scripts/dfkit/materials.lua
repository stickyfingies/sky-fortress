-- What the fortress has to build WITH.
-- A building whose material is missing is queued and then silently never built,
-- which reads exactly like a failure. Check here before blaming the order.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local logs, stone, bars, cloth, seeds = 0, 0, 0, 0, 0
for _, it in ipairs(df.global.world.items.all) do
    if not it.flags.dead_dwarf and not it.flags.garbage_collect
       and not it.flags.trader then
        local t = it:getType()
        local n = it:getStackSize()
        if t == df.item_type.WOOD then logs = logs + n
        elseif t == df.item_type.BOULDER then stone = stone + n
        elseif t == df.item_type.BAR then bars = bars + n
        elseif t == df.item_type.CLOTH then cloth = cloth + n
        elseif t == df.item_type.SEEDS then seeds = seeds + n end
    end
end

print('LOGS: ' .. logs)
print('STONE: ' .. stone)
print('METAL BARS: ' .. bars)
print('CLOTH: ' .. cloth)
print('SEEDS: ' .. seeds)

-- trees standing on the map, since "sparse" is not "none"
local trees = 0
for _, p in ipairs(df.global.world.plants.all) do
    if p.tree_info and not p.damage_flags.dead then trees = trees + 1 end
end
print('LIVING TREES ON THE MAP: ' .. trees)
if logs < 3 and trees > 0 then
    print('  No logs, but there are trees. They must be cut down before you can')
    print('  build anything from wood.')
end
