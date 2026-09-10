--@ module = true
-- Shared helpers for the dfkit verbs.

local MONTHS = {'Granite','Slate','Felsite','Hematite','Malachite','Galena',
                'Limestone','Sandstone','Timber','Moonstone','Opal','Obsidian'}
local SEASONS = {'spring','spring','spring','summer','summer','summer',
                 'autumn','autumn','autumn','winter','winter','winter'}

-- The root both principals share. One per container; not per fortress.
function harness_root()
    return os.getenv('DFK_HARNESS')
        or ((os.getenv('DF_ROOT') or '/opt/df') .. '/harness')
end

-- The name a fortress's directory is filed under.
--
-- (id1,id2) names the world and survives worldgen; site_id names the fort
-- within it. Plain and greppable on purpose: it has to be derivable from a
-- `site` file by a shell script with no game loaded, which rules out hashing.
function site_key(id)
    return string.format('%d-%d-%d', id.id1, id.id2, id.site)
end

-- The TURN'S PIN: which fortress a running turn claimed, if one is running.
--
-- It exists because step 4 took the wrong-fortress check's teeth out. The
-- binding in `site` used to answer "is the loaded game the fortress this
-- harness state belongs to" -- but the state directory is now KEYED by the
-- loaded game's identity, so bound and live agree by construction and the
-- comparison has become a checksum on a file (EXECUTIVE-CORE.md 11.6). The pin
-- is what gives the gate something real to compare against again: the server
-- writes it when a turn is claimed and removes it when the turn ends, and it
-- names a fortress that does NOT move when the player changes fortresses. A
-- switch mid-turn -- the 11.5 window -- is visible here and nowhere else.
--
-- One per container rather than one per fortress: one DF process holds at most
-- one active fortress, so at most one turn can be running against one. It is
-- deliberately at the shared root, where a caller with no fortress loaded can
-- still find it -- which is exactly the case it has to answer.
function pin_path()
    return harness_root() .. '/.pin'
end

function read_pin()
    local f = io.open(pin_path(), 'r')
    if not f then return nil end
    local pin = {}
    for line in f:lines() do
        local k, v = line:match('^(%w+)=(.*)$')
        if k then pin[k] = v end
    end
    f:close()
    if not pin.key or pin.key == '' then return nil end
    return pin
end

-- Where THIS fortress keeps its own data.
--
-- At /opt this resolved through /opt/forts/.active, the one record of which of
-- several fortresses was live. Sky Fortress was built on the premise of one
-- game per container, so this collapsed to a constant -- and the premise was
-- wrong (EXECUTIVE-CORE.md 11.1). A container holds at most one ACTIVE
-- fortress and any number of dormant ones, so the path is per-fortress again:
--
--   u.fortpath('state/anchor')
--     ->  /opt/df/harness/forts/656510743-1242756465-247/state/anchor
--
-- It must agree with dfk's own `fortpath`, which is the bash side of the same
-- decision, and with `play`'s. All three honour DFK_HARNESS so they can be
-- pointed at a scratch directory together during tests, and none of them
-- invents a fallback: this directory has to be inside saves.py's SAVE_DIRS or
-- the fortress forgets its own anchor across a container restart (2.2).
--
-- With no fortress loaded this ERRORS rather than returning the root. A flat
-- fallback is how the old layout would come back: one ungated caller writing
-- an anchor to a path no fortress owns, silently, for ever. Every caller here
-- is behind require_fort() already, so reaching this is a bug and should read
-- like one.
function fortpath(rel)
    local id = site_identity()
    -- Defensive, and it should never fire: check_site() refuses this exact
    -- disagreement with a sentence a person can act on, and every caller here
    -- is behind it. Reaching this means a writer got past the gate, so it dies
    -- rather than resolving -- to EITHER fortress. The turn's directory would
    -- be the wrong one to write a switched-to fortress's state into, and the
    -- live one would be the wrong place to file the turn.
    local pin = read_pin()
    if pin and (not id or site_key(id) ~= pin.key) then
        qerror(string.format(
            'fortpath() while turn %s is pinned to fortress %s and the game has ' ..
            '%s: refusing to resolve a path for either. The gate above this ' ..
            'should have refused already; reaching here is a missing gate.',
            pin.session or '?', pin.key, id and site_key(id) or 'no fortress loaded'))
    end
    if not id then
        qerror('fortpath() with no fortress loaded: there is no fortress ' ..
               'directory to resolve. This is a missing gate, not a missing file.')
    end
    local path = harness_root() .. '/forts/' .. site_key(id) .. '/' .. (rel or '')
    -- Create the parent. At /opt these directories were made by `dfk newfort`,
    -- which does not port, so nothing else would ever make them - and a missing
    -- directory here does not announce itself: io.open(path, 'w') simply returns
    -- nil and every caller that ignores it carries on. That is how the anchor,
    -- which the comment above where.lua calls FIXED, silently moved.
    local dir = path:match('^(.*)/[^/]*$')
    if dir then dfhack.filesystem.mkdir_recursive(dir) end
    return path
end

-- Write a harness file, or die saying so.
--
-- The rule this exists to enforce is the harness's second: a failed write must
-- be fatal, never a fall-through to a stale file or a silently dropped value
-- (BUILDER.md, "Traps that have already bitten").
function writefile(path, text)
    local w = io.open(path, 'w')
    if not w then
        qerror('DFKIT-ERROR: cannot write ' .. path ..
               ' - the harness state directory is not writable.')
    end
    w:write(text)
    w:close()
end

-- Wildlife brawls flood the announcement stream and drown out the fortress's
-- own news. The old rule dropped anything starting "The ", which also threw away
-- "The outpost liaison has arrived" and "The caravan has arrived" - real events
-- a player wants to hear about. Match the fighting instead of the article.
local COMBAT_WORDS = {
    'attacks', 'bites', 'punches', 'kicks', 'scratches', 'slaps', 'strikes',
    'charges at', 'misses', 'bashes', 'stabs', 'slashes', 'blocks', 'deflects',
    'parries', 'dodges', 'is propelled', 'bruis', 'fractur', 'tears apart',
    'mangles', 'has been struck down', 'gives in to pain', 'passes out',
}
function is_combat_spam(t)
    if not t:match('^The ') then return false end
    for _, w in ipairs(COMBAT_WORDS) do
        if t:find(w, 1, true) then return true end
    end
    return false
end

function ordinal(n)
    local s = 'th'
    if n % 100 < 11 or n % 100 > 13 then
        local d = n % 10
        if d == 1 then s = 'st' elseif d == 2 then s = 'nd' elseif d == 3 then s = 'rd' end
    end
    return n .. s
end

-- 1200 ticks/day, 33600 ticks/month, 403200 ticks/year
function gamedate()
    local t = df.global.cur_year_tick
    local mi = math.floor(t / 33600) + 1
    if mi > 12 then mi = 12 end
    local day = math.floor((t % 33600) / 1200) + 1
    return {
        year = df.global.cur_year, month = MONTHS[mi], day = day,
        season = SEASONS[mi], tick = t,
        text = string.format('%s %s, %s, year %d', ordinal(day), MONTHS[mi], SEASONS[mi], df.global.cur_year),
    }
end

-- strip DF colour markup from announcement/report text
function clean(s)
    s = tostring(s or '')
    s = s:gsub('%[C:%d+:%d+:%d+%]', '')
    s = s:gsub('%[B%]', ' ')
    s = s:gsub('%[R%]', ' ')
    s = s:gsub('%s+', ' ')
    return (s:gsub('^%s*(.-)%s*$', '%1'))
end

function citizens()
    local out = {}
    for _, u in ipairs(df.global.world.units.active) do
        if dfhack.units.isCitizen(u) and dfhack.units.isAlive(u) then
            out[#out + 1] = u
        end
    end
    return out
end

-- Which fortress the LOADED GAME is, independent of what the harness state
-- says we are playing. (id1, id2) names the world and survives worldgen; site_id
-- names the fort within it, so the pair still separates two forts played in the
-- same world. Returns nil when no fortress is loaded.
function site_identity()
    if not dfhack.isMapLoaded() or not dfhack.world.isFortressMode() then return nil end
    local h = df.global.world.cur_savegame.world_header
    local ok, name = pcall(function()
        return dfhack.translation.translateName(
            df.global.world.world_data.active_site[0].name)
    end)
    return {
        id1 = h.id1, id2 = h.id2, site = df.global.plotinfo.site_id,
        name = ok and name or '?', world = h.world_name,
    }
end

local function read_binding(path)
    local f = io.open(path, 'r')
    if not f then return nil end
    local b = {}
    for line in f:lines() do
        local k, v = line:match('^(%w+)=(.*)$')
        if k then b[k] = v end
    end
    f:close()
    if not (b.id1 and b.id2 and b.site) then return nil end
    return b
end

-- Bind a fortress directory to the save it belongs to, and refuse to act when
-- the loaded game is a DIFFERENT fortress. Without this, three things fail
-- silently and identically: switching .active without loading that save, the
-- window between `dfk newfort` and actually embarking, and a DF restart landing
-- on the title screen or the wrong save. In all three the harness reads one
-- fortress and writes its story into another's file. See /opt/JOURNAL.md 37.
--
-- Unembarked forts stay unbound and silent - there is nothing to compare yet.
-- Binding happens on first sight of a loaded fortress, which is exactly when the
-- answer is knowable.
function check_site()
    local live = site_identity()
    -- THE PIN FIRST, and before fortpath(), which qerrors on this same
    -- disagreement and would kill the script before the sentence below could
    -- be printed. Before the map check too, in both callers: with a turn
    -- pinned, "no fortress is loaded" is the wrong thing to say -- the
    -- fortress the TURN is on has left, and reporting an empty game sends
    -- whoever reads it looking for a crash instead of for the switch.
    local pin = read_pin()
    if pin and (not live or site_key(live) ~= pin.key) then
        print(string.format(
            'DFKIT-ERROR: the fortress this turn belongs to is not the one ' ..
            'loaded. Turn %s began on fortress %s; the game now has %s. A turn ' ..
            'cannot follow the player across a switch: acting now would read one ' ..
            'fortress and write this turn into the other\'s files. Nothing was ' ..
            'done. The turn ends here; the fortress the player chose is unharmed.',
            pin.session or '?', pin.key,
            live and site_key(live) or 'no fortress loaded at all'))
        return false
    end
    if not live then return true end          -- nothing loaded; not our problem
    local path = fortpath('site')
    local bound = read_binding(path)
    if not bound then
        local f = io.open(path, 'w')
        if f then
            f:write(string.format(
                'id1=%d\nid2=%d\nsite=%d\nname=%s\nworld=%s\n',
                live.id1, live.id2, live.site, live.name, live.world))
            f:close()
        end
        return true
    end
    if tonumber(bound.id1) == live.id1 and tonumber(bound.id2) == live.id2
       and tonumber(bound.site) == live.site then
        return true
    end
    print(string.format(
        'DFKIT-ERROR: wrong fortress loaded. The harness state describes "%s", ' ..
        'but the game has "%s" loaded. Acting now would read one fortress and ' ..
        'write its state into the other\'s files. This means the restored save ' ..
        'and the restored harness directory disagree - check which snapshot was ' ..
        'restored before going further.',
        bound.name or '?', live.name))
    return false
end

function require_fort()
    -- check_site() BEFORE the map check, for the reason given inside it: with a
    -- turn pinned to a fortress that has left, this used to answer "no fortress
    -- is loaded", which is true of the game and useless about the turn. With no
    -- pin the new branch is silent and this reads exactly as it always did.
    if not check_site() then return false end
    if not dfhack.isMapLoaded() or not dfhack.world.isFortressMode() then
        print('DFKIT-ERROR: no fortress is loaded')
        return false
    end
    return true
end

-- True only for real injury. `#body.wounds > 0` is NOT a valid test: benign
-- syndromes (e.g. getting rained on) create zero-symptom wound entries with
-- attacker_unit_id = -1, which made every dwarf read as "wounded".
function is_hurt(unit)
    for i = 0, 31 do
        local ok, v = pcall(function() return unit.health.flags[i] end)
        if ok and v then return true end
    end
    for _, w in ipairs(unit.body.wounds) do
        if w.pain > 0 or w.paralysis > 0 or w.numbness > 0 or w.fever > 0
           or w.nausea > 0 or w.dizziness > 0 or w.attacker_unit_id >= 0 then
            return true
        end
    end
    return false
end
