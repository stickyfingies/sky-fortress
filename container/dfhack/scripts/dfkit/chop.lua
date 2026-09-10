-- chop [n] -- designate the n nearest trees for felling.
-- Writes a #dig blueprint marking tree tiles with "t" and prints the position
-- to apply it at, or DFKIT-ERROR.
--
-- Logs are the bottleneck for almost everything built from wood, and nothing
-- else in the harness produces them: trees stand until somebody designates them.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local args = {...}
local want = tonumber(args[1]) or 20
local BP = ((os.getenv('DF_ROOT') or '/opt/df')
              .. '/dfhack-config/blueprints/dfkit_chop.csv')

local f = io.open(u.fortpath('state/anchor'), 'r')
if not f then print('DFKIT-ERROR: no anchor; run `dfk where` first') return end
local s = f:read('*a'); f:close()
local ax, ay, az = s:match('(%-?%d+),(%-?%d+),(%-?%d+)')
ax, ay, az = tonumber(ax), tonumber(ay), tonumber(az)

-- collect living trees on the surface level, nearest first
local trees = {}
for _, pl in ipairs(df.global.world.plants.all) do
    if pl.tree_info and not pl.damage_flags.dead and pl.pos.z == az then
        local d = (pl.pos.x - ax) ^ 2 + (pl.pos.y - ay) ^ 2
        trees[#trees + 1] = {x = pl.pos.x, y = pl.pos.y, d = d}
    end
end
if #trees == 0 then
    print('DFKIT-ERROR: no living trees on the fortress level to cut')
    return
end
table.sort(trees, function(a, b) return a.d < b.d end)

local chosen = {}
for i = 1, math.min(want, #trees) do chosen[#chosen + 1] = trees[i] end

-- bounding box, then a grid with "t" on tree tiles and "," elsewhere
local x1, y1, x2, y2 = 1e9, 1e9, -1e9, -1e9
local mark = {}
for _, t in ipairs(chosen) do
    if t.x < x1 then x1 = t.x end
    if t.x > x2 then x2 = t.x end
    if t.y < y1 then y1 = t.y end
    if t.y > y2 then y2 = t.y end
    mark[t.x .. ',' .. t.y] = true
end

local out = io.open(BP, 'w')
if not out then print('DFKIT-ERROR: cannot write ' .. BP) return end
out:write('#dig label(chop) fell the nearest trees\n')
for y = y1, y2 do
    local row = {}
    for x = x1, x2 do
        row[#row + 1] = mark[x .. ',' .. y] and 't' or ''
    end
    out:write(table.concat(row, ',') .. '\n')
end
out:close()

print(string.format('TREES: %d', #chosen))
print(string.format('AT: %d,%d,%d', x1, y1, az))
