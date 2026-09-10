-- The fortress anchor: a FIXED point, persisted on first use.
-- It must not follow a dwarf around, or successive digs will not line up.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local FILE = u.fortpath('state/anchor')
local ax, ay, az

local f = io.open(FILE, 'r')
if f then
    local s = f:read('*a'); f:close()
    ax, ay, az = s:match('(%-?%d+),(%-?%d+),(%-?%d+)')
    ax, ay, az = tonumber(ax), tonumber(ay), tonumber(az)
end

if not az then
    local cits = u.citizens()
    if #cits == 0 then print('DFKIT-ERROR: no living citizens') return end
    ax, ay, az = cits[1].pos.x, cits[1].pos.y, cits[1].pos.z
    -- Fatal on failure: an anchor that fails to persist is recomputed from
    -- whichever citizen happens to be standing where next time, and then the
    -- "fixed" point above is not fixed and successive digs do not line up.
    u.writefile(FILE, ('%d,%d,%d'):format(ax, ay, az))
end

print(string.format('ANCHOR: %d,%d,%d  (the fortress entrance - fixed)', ax, ay, az))
local x, y, z = dfhack.maps.getTileSize()
print(string.format('MAP: %d x %d, %d levels deep', x, y, z))
print('SURFACE LEVEL: ' .. az .. '  (this level is open ground - it CANNOT be mined)')
print('DIGGABLE ROCK STARTS AT: ' .. (az - 1))
