-- What physically exists at the fortress. Use this to CHECK REALITY instead of
-- guessing from dwarf positions or blueprint counts, both of which mislead.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local f = io.open(u.fortpath('state/anchor'), 'r')
if not f then print('DFKIT-ERROR: no anchor yet; run `dfk where` first') return end
local s = f:read('*a'); f:close()
local ax, ay, az = s:match('(%-?%d+),(%-?%d+),(%-?%d+)')
ax, ay, az = tonumber(ax), tonumber(ay), tonumber(az)

local function shape(x, y, z)
    local tt = dfhack.maps.getTileType(x, y, z)
    if not tt then return 'UNKNOWN' end
    return df.tiletype_shape[df.tiletype.attrs[tt].shape]
end

print(('ANCHOR: %d,%d,%d'):format(ax, ay, az))
local entr = shape(ax, ay, az)
print('ENTRANCE (surface): ' .. (entr:find('STAIR') and 'a stairway leads down - GOOD'
      or 'no stairway yet - run `dfk dig home`'))

-- how much is hollowed out on each level below, and how deep the stairs reach
local deepest = nil
for z = az - 1, math.max(az - 20, 0), -1 do
    local open, pending = 0, 0
    for x = ax - 12, ax + 12 do
        for y = ay - 12, ay + 12 do
            local sh = shape(x, y, z)
            if sh == 'FLOOR' or sh:find('STAIR') then open = open + 1 end
            local fl = dfhack.maps.getTileFlags(x, y, z)
            if fl and fl.dig ~= df.tile_dig_designation.No then pending = pending + 1 end
        end
    end
    if open > 0 or pending > 0 then
        deepest = z
        print(('  level %d: %d tiles hollowed out%s'):format(z, open,
              pending > 0 and (', ' .. pending .. ' still marked to dig') or ''))
    end
end
if not deepest then print('  nothing has been dug yet') end

local below = 0
for _, c in ipairs(u.citizens()) do if c.pos.z < az then below = below + 1 end end
print(('DWARVES UNDERGROUND RIGHT NOW: %d of %d'):format(below, #u.citizens()))
print('(dwarves idle on the surface does NOT mean nothing was dug)')
