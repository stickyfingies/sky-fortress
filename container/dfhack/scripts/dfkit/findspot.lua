-- findspot <w> <h> <z|surface|under> -- locate a free w x h area to build on.
-- Prints "x,y,z" (the top-left corner) or a DFKIT-ERROR.
--
-- Buildings need clear, already-excavated floor. Making the model guess
-- coordinates is how it ends up designating into solid rock or on top of the
-- stairs, so it should always ask here first.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local args = {...}
local w = tonumber(args[1]) or 3
local h = tonumber(args[2]) or 3
local where = args[3] or 'under'

local f = io.open(u.fortpath('state/anchor'), 'r')
if not f then print('DFKIT-ERROR: no anchor; run `dfk where` first') return end
local s = f:read('*a'); f:close()
local ax, ay, az = s:match('(%-?%d+),(%-?%d+),(%-?%d+)')
ax, ay, az = tonumber(ax), tonumber(ay), tonumber(az)

local z
if where == 'surface' then z = az
elseif where == 'under' then z = az - 1
else z = tonumber(where) or (az - 1) end

local function ok_tile(x, y)
    local tt = dfhack.maps.getTileType(x, y, z)
    if not tt then return false end
    local sh = df.tiletype_shape[df.tiletype.attrs[tt].shape]
    -- must be plain walkable floor: not a stair, not a wall, not open space
    if sh ~= 'FLOOR' then return false end
    if dfhack.buildings.findAtTile(xyz2pos(x, y, z)) then return false end
    local fl = dfhack.maps.getTileFlags(x, y, z)
    if fl and fl.dig ~= df.tile_dig_designation.No then return false end
    return true
end

-- Trade depots must sit at least 10 tiles from the map edge or wagons cannot
-- reach them (DF wiki, Trade depot). Keep everything clear of the margin.
local MARGIN = 10
local mx, my = dfhack.maps.getTileSize()

local function area_ok(x0, y0)
    if x0 < MARGIN or y0 < MARGIN then return false end
    if x0 + w - 1 > mx - MARGIN or y0 + h - 1 > my - MARGIN then return false end
    for x = x0, x0 + w - 1 do
        for y = y0, y0 + h - 1 do
            if not ok_tile(x, y) then return false end
        end
    end
    return true
end

-- search outward from the anchor so buildings cluster near the fortress
for radius = 0, 30 do
    for dx = -radius, radius do
        for dy = -radius, radius do
            if math.max(math.abs(dx), math.abs(dy)) == radius then
                local x0, y0 = ax + dx, ay + dy
                if area_ok(x0, y0) then
                    print(string.format('%d,%d,%d', x0, y0, z))
                    return
                end
            end
        end
    end
end

print('DFKIT-ERROR: no clear ' .. w .. 'x' .. h .. ' space at level ' .. z ..
      '. Dig more room first (`dfk dig home`, or dig a wider hall).')
