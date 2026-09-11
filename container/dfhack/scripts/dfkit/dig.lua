-- `dfk dig <kind> x,y,z [x2,y2,z2]`: mark one tile, or the box between two
-- corners, for digging.
--
-- Through quickfort, whose rules are the game's, with the blueprint handed over
-- as data rather than written to a file: the blueprints directory belongs to
-- the game, and the agent that calls this cannot write there.
--
-- Checked against the MAP afterwards, tile by tile, because quickfort's own
-- report is two counts and no reasons. Every tile that did not take is named in
-- words, with what that ground WILL take. Nothing is substituted: a mine order
-- on open ground is not quietly turned into a channel, because a channel is a
-- hole in the ground above the fortress, and the turn would go on to report
-- the thing it asked for.
local u = reqscript('dfkit/util')
local tiles = reqscript('dfkit/tiles')
local quickfort = reqscript('quickfort')
if not u.require_fort() then return end

-- Big enough for any room or stairwell; small enough that a typo in one corner
-- does not hand the miners a thousand levels of work.
local MAX_TILES = 4096

local args = {...}
local verb = args[1]
local n = {}
for i = 2, #args do n[#n + 1] = tonumber(args[i]) end
if not verb or (#n ~= 3 and #n ~= 6) then
    print('DFKIT-ERROR: usage: dfk dig <kind> x,y,z [x2,y2,z2]')
    return
end
local kind = tiles.kind(verb)
if not kind and verb ~= 'stairs' and verb ~= 'clear' then
    print('DFKIT-ERROR: there is no kind of digging called ' .. verb)
    return
end

local xa, ya, za = n[1], n[2], n[3]
local xb, yb, zb = n[4] or xa, n[5] or ya, n[6] or za
local x1, x2 = math.min(xa, xb), math.max(xa, xb)
local y1, y2 = math.min(ya, yb), math.max(ya, yb)
local z1, z2 = math.min(za, zb), math.max(za, zb)
local count = (x2 - x1 + 1) * (y2 - y1 + 1) * (z2 - z1 + 1)
if count > MAX_TILES then
    print(('DFKIT-ERROR: that box is %d tiles, and one order takes at most %d. ' ..
           'Nothing was marked. Mark it in parts.'):format(count, MAX_TILES))
    return
end
for _, c in ipairs{{xa, ya, za}, {xb, yb, zb}} do
    if not dfhack.maps.isValidTilePos(c[1], c[2], c[3]) then
        local X, Y, Z = dfhack.maps.getTileSize()
        print(('DFKIT-ERROR: %d,%d,%d is off the map (x 0-%d, y 0-%d, levels 0-%d). ' ..
               'Nothing was marked.'):format(c[1], c[2], c[3], X - 1, Y - 1, Z - 1))
        return
    end
end

-- The kind each level gets. `stairs` is a flight: down from its top level, up
-- into its bottom one, both ways on the levels between. On a single level it
-- is an up/down stair, which joins whatever is above and below.
local function kind_at(z)
    if verb ~= 'stairs' then return kind end
    if z1 == z2 then return tiles.kind('up-down-stair') end
    if z == z2 then return tiles.kind('down-stair') end
    if z == z1 then return tiles.kind('up-stair') end
    return tiles.kind('up-down-stair')
end

local NO = df.tile_dig_designation.No
local data, sent, already = {}, {}, 0
for z = z1, z2 do
    local k = kind_at(z)
    local sym = k and k.sym or 'x'
    local want = k and df.tile_dig_designation[k.dig] or NO
    for y = y1, y2 do
        for x = x1, x2 do
            local flags = dfhack.maps.getTileFlags(x, y, z)
            if flags.dig == want then
                -- Left out, not re-sent: quickfort cancels the dig job already
                -- on a tile it designates, so sending the same order again
                -- would pull a miner off work they had started.
                already = already + 1
            else
                local grid = data[z - z1] or {}
                data[z - z1] = grid
                grid[y - y1] = grid[y - y1] or {}
                grid[y - y1][x - x1] = sym
                sent[#sent + 1] = {x=x, y=y, z=z, was=flags.dig, want=want, kind=k}
            end
        end
    end
end
if #sent > 0 then
    quickfort.apply_blueprint{mode='dig', data=data, pos=xyz2pos(x1, y1, z1)}
end

local changed, blind, instead, refused, order = 0, 0, {}, {}, {}
for _, t in ipairs(sent) do
    local flags = dfhack.maps.getTileFlags(t.x, t.y, t.z)
    if flags.dig ~= t.was then
        changed = changed + 1
        if flags.hidden then blind = blind + 1 end
        if flags.dig ~= t.want then
            local label = ('%s instead of %s'):format(tiles.kind_for_dig(flags.dig), t.kind.name)
            instead[label] = (instead[label] or 0) + 1
        end
    else
        local what = tiles.what(t.x, t.y, t.z) or 'unrevealed ground'
        local why = tiles.obstacle(t.x, t.y, t.z)
        local key = what .. '|' .. (why or '')
        if not refused[key] then
            refused[key] = {n=0, at=t, what=what, why=why}
            order[#order + 1] = key
        end
        refused[key].n = refused[key].n + 1
    end
end

local size = ('%dx%d'):format(x2 - x1 + 1, y2 - y1 + 1)
local span = z1 == z2 and ('on level %d'):format(z1) or ('across levels %d-%d'):format(z1, z2)
if verb == 'clear' then
    print(('Clearing every dig order from %s tile(s) %s, %d,%d to %d,%d.')
          :format(size, span, x1, y1, x2, y2))
    print(('  %d tile(s) cleared.'):format(changed))
    if already > 0 then print(('  %d tile(s) had no dig order to clear.'):format(already)) end
    print(('CLEARED: none of the %d tile(s) carries a dig order now.'):format(count - #order))
    return
end

local says = kind and kind.says
    or (z1 == z2 and 'cut into a stairway going both up and down'
                  or 'cut into one stairway running between those levels')
print(('Marking %s tile(s) %s, %d,%d to %d,%d, to be %s.'):format(size, span, x1, y1, x2, y2, says))
if changed > 0 then print(('  %d tile(s) newly marked.'):format(changed)) end
if blind > 0 then
    print(('  %d of them unrevealed, so marked blind: what is in that ground is found ' ..
           'out when a dwarf digs into it.'):format(blind))
end
for label, many in pairs(instead) do
    print(('  %d tile(s) marked as %s: that is what the game makes of this order ' ..
           'on that ground.'):format(many, label))
end
if already > 0 then
    print(('  %d tile(s) were already marked this way, and were left alone.'):format(already))
end
for _, key in ipairs(order) do
    local r = refused[key]
    local yes = tiles.markable(r.at.x, r.at.y, r.at.z)
    print(('  %d tile(s) NOT marked - %s%s.'):format(r.n, r.what, r.why and (': ' .. r.why) or ''))
    print(('      That ground takes: %s.  (e.g. %d,%d,%d; `dfk inspect` it for more)')
          :format(#yes > 0 and table.concat(yes, ', ') or 'no digging at all',
                  r.at.x, r.at.y, r.at.z))
end
if changed + already == 0 then
    print('NOTHING WAS MARKED. No dwarf has been given any work by this order.')
    return
end
print(('MARKED: %d of %d tile(s) carry an order to dig.'):format(changed + already, count))
if changed > 0 then
    print('  Miners dig on their own schedule - `dfk run` to let them work, then `dfk look`.')
end
