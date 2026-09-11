-- `dfk inspect x,y,z`: one tile, in words.
--
-- For the moment an order will not take. quickfort counts a refused tile and
-- says nothing about why, and the harness used to fill that silence with
-- "almost always ALREADY DUG" -- false for open ground, where a mine order is
-- refused because there is nothing there to mine. A turn told that would go on
-- to report a stairway that was never going to exist. This names the ground,
-- what is marked on it, and what CAN be marked there instead.
local u = reqscript('dfkit/util')
local tiles = reqscript('dfkit/tiles')
if not u.require_fort() then return end

local args = {...}
local x, y, z = tonumber(args[1]), tonumber(args[2]), tonumber(args[3])
if not (x and y and z) then
    print('DFKIT-ERROR: usage: dfk inspect x,y,z')
    return
end
if not dfhack.maps.isValidTilePos(x, y, z) then
    local X, Y, Z = dfhack.maps.getTileSize()
    print(('DFKIT-ERROR: %d,%d,%d is off the map (x 0-%d, y 0-%d, levels 0-%d).')
          :format(x, y, z, X - 1, Y - 1, Z - 1))
    return
end

local level = ''
local f = io.open(u.fortpath('state/anchor'), 'r')
if f then
    local az = tonumber((f:read('*a')):match('%-?%d+,%-?%d+,(%-?%d+)'))
    f:close()
    if az == z then
        level = '  (the level of the fortress entrance)'
    elseif az then
        level = ('  (%d level(s) %s the fortress entrance)')
                :format(math.abs(z - az), z < az and 'below' or 'above')
    end
end
print(('TILE: %d,%d,%d%s'):format(x, y, z, level))

local flags, occupancy = dfhack.maps.getTileFlags(x, y, z)
local what, tiletype = tiles.what(x, y, z)
if what then
    print(('IS: %s  [%s]'):format(what, tiletype))
else
    print('IS: UNREVEALED - no dwarf has seen this ground, so what is in it is not known.')
end

local marked = tiles.marked(x, y, z)
if marked then
    local job, worker = tiles.dig_job(x, y, z)
    local progress = worker and (dfhack.units.getReadableName(worker) .. ' is digging it now')
        or job and 'the job is posted and nobody has taken it yet'
        or 'no job has been made from it yet'
    print(('MARKED: to dig - %s (%s)'):format(marked, progress))
else
    print('MARKED: nothing')
end

-- What stands on the tile, only where a dwarf could see it.
if what then
    if flags.flow_size > 0 then
        print(('LIQUID: %s, %d/7 deep'):format(
            flags.liquid_type == df.tile_liquid.Magma and 'magma' or 'water', flags.flow_size))
    else
        print('LIQUID: none')
    end
    if flags.water_table then
        print('AQUIFER: yes - water seeps into anything dug out here')
    end
    local building = dfhack.buildings.findAtTile(x, y, z)
    if building then
        local finished = building:getBuildStage() >= building:getMaxBuildStage()
        print(('BUILDING: %s%s'):format(dfhack.buildings.getName(building),
                                        finished and '' or ' (not finished)'))
    else
        print('BUILDING: none')
    end
    local here = {}
    for _, unit in ipairs(df.global.world.units.active) do
        if unit.pos.x == x and unit.pos.y == y and unit.pos.z == z and dfhack.units.isAlive(unit) then
            here[#here + 1] = dfhack.units.getReadableName(unit)
        end
    end
    print('CREATURES: ' .. (#here > 0 and table.concat(here, '; ') or 'none'))
    print('ITEMS: ' .. (occupancy.item and 'something lies here' or 'none'))
end

local yes, no = tiles.markable(x, y, z)
print(('CAN BE MARKED: %s'):format(#yes > 0 and
      (table.concat(yes, ', ') .. ('   -> dfk dig <kind> %d,%d,%d'):format(x, y, z)) or 'nothing'))
if #no > 0 then
    local why = tiles.obstacle(x, y, z)
    print(('CANNOT: %s%s'):format(table.concat(no, ', '), why and (' - ' .. why) or ''))
end
if not what then
    print('(unrevealed ground takes any dig order blind; what it hits is found out ' ..
          'when a dwarf digs there)')
end
