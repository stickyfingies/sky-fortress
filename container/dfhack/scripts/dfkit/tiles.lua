--@ module = true
-- One tile, in words, and what can be marked on it.
--
-- Shared by `dfk inspect` and `dfk dig <kind>` so the two cannot disagree. And
-- what can be marked is not a rule written here: it is quickfort's own, asked
-- with a dry run. `dfk dig` designates THROUGH quickfort, so a list kept in this
-- file would be a second copy of the rules, free to drift from the one that
-- actually decides.

local quickfort = reqscript('quickfort')
local utils = require('utils')

-- What `dfk dig` offers. `dig` is the tile_dig_designation the game holds once
-- the kind is marked, which is how the map is checked afterwards.
KINDS = {
    {name='mine', sym='d', dig='Default', says='mined out, leaving a floor'},
    {name='channel', sym='h', dig='Channel',
     says='dug out floor and all, opening a hole onto the level below'},
    {name='ramp', sym='r', dig='Ramp', says='carved into a ramp up to the level above'},
    {name='down-stair', sym='j', dig='DownStair', says='cut into a stairway going down'},
    {name='up-stair', sym='u', dig='UpStair', says='cut into a stairway going up'},
    {name='up-down-stair', sym='i', dig='UpDownStair',
     says='cut into a stairway going both up and down'},
}

function kind(name)
    for _, k in ipairs(KINDS) do
        if k.name == name then return k end
    end
end

-- A tile_dig_designation back to the word `dfk dig` uses for it.
function kind_for_dig(value)
    for _, k in ipairs(KINDS) do
        if df.tile_dig_designation[k.dig] == value then return k.name end
    end
    return tostring(df.tile_dig_designation[value] or value)
end

-- Would quickfort mark this tile with this symbol? Nothing is changed.
function accepts(sym, x, y, z)
    local stats = quickfort.apply_blueprint{mode='dig', data=sym,
                                            pos=xyz2pos(x, y, z), dry_run=true}
    return stats.dig_designated ~= nil and stats.dig_designated.value > 0
end

-- The kinds this tile takes, and the kinds it does not.
function markable(x, y, z)
    local yes, no = {}, {}
    for _, k in ipairs(KINDS) do
        table.insert(accepts(k.sym, x, y, z) and yes or no, k.name)
    end
    return yes, no
end

local SHAPES = {
    WALL='solid %s', FLOOR='a %s floor', EMPTY='open air',
    RAMP='a %s ramp', RAMP_TOP='the open space above a ramp',
    STAIR_UP='an up stairway cut in %s', STAIR_DOWN='a down stairway cut in %s',
    STAIR_UPDOWN='an up/down stairway cut in %s', FORTIFICATION='a %s fortification',
    BOULDER='a %s boulder', PEBBLES='%s pebbles', SHRUB='a shrub', SAPLING='a sapling',
    TRUNK_BRANCH='part of a tree trunk', BRANCH='a tree branch', TWIG='tree twigs',
    BROOK_BED='a brook bed', BROOK_TOP='the surface of a brook',
    ENDLESS_PIT='a bottomless pit',
}
local MATERIALS = {
    SOIL='soil', STONE='stone', FEATURE='stone', LAVA_STONE='volcanic stone',
    MINERAL='ore', FROZEN_LIQUID='ice', GRASS_LIGHT='grass', GRASS_DARK='grass',
    GRASS_DRY='dry grass', GRASS_DEAD='dead grass', TREE='wood', ROOT='root',
    MUSHROOM='mushroom', PLANT='plant', DRIFTWOOD='driftwood', ASHES='ash',
    MAGMA='magma', POOL='pool', BROOK='brook', RIVER='river', CAMPFIRE='campfire',
    FIRE='fire', HFS='strange', UNDERWORLD_GATE='strange',
}

-- What the tile is, as a phrase ("a grass floor, open to the sky"), and the
-- game's own name for its tiletype.
--
-- nil for an unrevealed tile. Saying what is in ground no dwarf has seen is
-- revealing the map, which a player cannot do, so neither does the harness.
function what(x, y, z)
    local tt = dfhack.maps.getTileType(x, y, z)
    local flags = dfhack.maps.getTileFlags(x, y, z)
    if not tt or flags.hidden then return nil end
    local attrs = df.tiletype.attrs[tt]
    local shape = df.tiletype_shape[attrs.shape] or 'NONE'
    local material = df.tiletype_material[attrs.material] or 'NONE'
    local phrase
    if material == 'CONSTRUCTION' then
        phrase = 'a constructed ' .. shape:lower():gsub('_', ' ')
    else
        local pattern = SHAPES[shape] or shape:lower():gsub('_', ' ')
        phrase = pattern:format(MATERIALS[material] or material:lower())
    end
    local sky = flags.outside and 'open to the sky'
        or flags.subterranean and 'underground' or 'under a roof'
    return ('%s, %s'):format(phrase, sky), df.tiletype[tt]
end

-- Why the kinds this tile refuses are refused, in one clause, or nil when
-- nothing stands in the way. The LIST of what it refuses is markable()'s; this
-- only has to put a reason to it that is true for every entry.
function obstacle(x, y, z)
    local tt = dfhack.maps.getTileType(x, y, z)
    if not tt then return 'it is off the map' end
    local flags, occupancy = dfhack.maps.getTileFlags(x, y, z)
    local X, Y = dfhack.maps.getTileSize()
    if x == 0 or y == 0 or x == X - 1 or y == Y - 1 then
        return 'it is the very edge of the map, which is never dug'
    end
    if occupancy.building ~= 0 then
        return 'a building stands on it, and nothing is dug through a building'
    end
    if flags.hidden then return nil end
    local attrs = df.tiletype.attrs[tt]
    local S, M = df.tiletype_shape, df.tiletype_material
    if attrs.material == M.CONSTRUCTION then
        return 'dwarves built it, and a construction is taken down, not dug'
    end
    if attrs.material == M.TREE then
        return 'it is part of a tree, which has to be felled first (`dfk chop`)'
    end
    local shape = attrs.shape
    if shape == S.EMPTY or shape == S.RAMP_TOP then
        return 'it is open air, with nothing in it to dig'
    end
    if shape == S.FLOOR or shape == S.BOULDER or shape == S.PEBBLES
            or shape == S.SHRUB or shape == S.SAPLING then
        return 'it is open ground, with no solid rock or soil in it to mine: ' ..
               'the way down from here is a channel or a stairway'
    end
    if shape == S.RAMP or shape == S.STAIR_UP or shape == S.STAIR_DOWN
            or shape == S.STAIR_UPDOWN then
        return 'it has already been cut into a ramp or a stairway'
    end
    if shape == S.WALL or shape == S.FORTIFICATION then return nil end
    return 'the game does not dig this kind of ground'
end

-- The dig order on the tile, in dfk's words, or nil.
function marked(x, y, z)
    local flags, occupancy = dfhack.maps.getTileFlags(x, y, z)
    if flags.dig == df.tile_dig_designation.No then return nil end
    local text = kind_for_dig(flags.dig)
    if occupancy.dig_marked then
        text = text .. ', as a plan only: nobody digs it until the plan is confirmed'
    end
    return text
end

-- The job a dig order on this tile has become, and the dwarf doing it, if any.
function dig_job(x, y, z)
    for _, job in utils.listpairs(df.global.world.jobs.list) do
        if job.pos.x == x and job.pos.y == y and job.pos.z == z
                and df.job_type.attrs[job.job_type].is_designation then
            return job, dfhack.job.getWorker(job)
        end
    end
end
