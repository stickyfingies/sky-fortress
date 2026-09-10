-- dossier <name fragment> -- everything the game knows about one dwarf.
--
-- Meant to be read by a language model so it can put words in this dwarf's
-- mouth. Every line is read out of the save: the skills they actually have, the
-- things they are actually feeling and why. The model supplies the voice; the
-- game supplies the person.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local args = {...}
local want = (args[1] or ''):lower()
if want == '' then print('DFKIT-ERROR: usage: dossier <part of a name>') return end

-- Dwarf names are stored in CP437, so "Alath" will not match "Al\134th".
-- Fold the high bytes down to their base letters before comparing.
local FOLD = {
    [129]='u',[130]='e',[131]='a',[132]='a',[133]='a',[134]='a',[135]='c',
    [136]='e',[137]='e',[138]='e',[139]='i',[140]='i',[141]='i',[142]='a',
    [143]='a',[144]='e',[145]='ae',[146]='ae',[147]='o',[148]='o',[149]='o',
    [150]='u',[151]='u',[152]='y',[153]='o',[154]='u',[160]='a',[161]='i',
    [162]='o',[163]='u',[164]='n',[165]='n',
}
local function fold(str)
    local out = {}
    for i = 1, #str do
        local b = str:byte(i)
        out[#out+1] = (b > 127) and (FOLD[b] or '') or string.char(b):lower()
    end
    return table.concat(out)
end

local unit
for _, x in ipairs(df.global.world.units.active) do
    if dfhack.units.isCitizen(x) and dfhack.units.isAlive(x) then
        if fold(dfhack.units.getReadableName(x)):find(fold(want), 1, true) then unit = x break end
    end
end
if not unit then print('DFKIT-ERROR: no living citizen matching "' .. want .. '"') return end

local soul = unit.status.current_soul
print('NAME: ' .. dfhack.units.getReadableName(unit))
print('AGE: ' .. tostring(df.global.cur_year - unit.birth_year))

local j = unit.job.current_job
local cap = 'nothing in particular'
if j then
    local a = df.job_type.attrs[j.job_type]
    cap = (a and a.caption) or tostring(df.job_type[j.job_type])
end
print('DOING RIGHT NOW: ' .. cap)

-- stress: in DF lower is happier, and the scale is wide
local st = soul.personality.stress
local mood
if st < -20000 then mood = 'serene, genuinely content'
elseif st < 0 then mood = 'in decent spirits'
elseif st < 25000 then mood = 'wearing thin'
elseif st < 60000 then mood = 'badly stressed'
else mood = 'on the edge of breaking' end
print('STATE OF MIND: ' .. mood .. ' (stress ' .. st .. ')')

print('SKILLED AT:')
local sk = {}
for _, s in ipairs(soul.skills) do sk[#sk+1] = {id = s.id, r = s.rating} end
table.sort(sk, function(a, b) return a.r > b.r end)
local LEVELS = {[0]='Dabbling','Novice','Adequate','Competent','Skilled','Proficient',
                'Talented','Adept','Expert','Professional','Accomplished','Great',
                'Master','High Master','Grand Master'}
for i = 1, math.min(#sk, 6) do
    local lvl = LEVELS[math.min(sk[i].r, 14)] or ('level ' .. sk[i].r)
    print(string.format('  %s %s', lvl, tostring(df.job_skill.attrs[sk[i].id].caption or df.job_skill[sk[i].id])))
end

print('TEMPERAMENT:')
local NOTABLE = {
    LOVE_PROPENSITY = {'warm and attached to people', 'cold towards people'},
    HATE_PROPENSITY = {'quick to loathe', 'slow to hate'},
    ENVY_PROPENSITY = {'covetous of what others have', 'untroubled by others\' fortune'},
    CHEER_PROPENSITY = {'irrepressibly cheerful', 'rarely cheerful'},
    DEPRESSION_PROPENSITY = {'prone to black moods', 'resistant to despair'},
    ANGER_PROPENSITY = {'quick-tempered', 'slow to anger'},
    ANXIETY_PROPENSITY = {'a worrier', 'unflappable'},
    BRAVERY = {'brave', 'easily frightened'},
    STRESS_VULNERABILITY = {'fragile under pressure', 'hard to rattle'},
    GREED = {'greedy', 'indifferent to wealth'},
    PERSEVERANCE = {'dogged', 'gives up easily'},
}
local traits = soul.personality.traits
for i = 0, 50 do
    local nm = df.personality_facet_type[i]
    if nm and NOTABLE[nm] then
        local v = traits[i]
        if v >= 76 then print('  ' .. NOTABLE[nm][1] .. ' (' .. v .. ')')
        elseif v <= 24 then print('  ' .. NOTABLE[nm][2] .. ' (' .. v .. ')') end
    end
end

-- Where they are standing, and what they could reasonably notice from there.
-- A voice without a place is half a scene.
local px, py, pz = unit.pos.x, unit.pos.y, unit.pos.z
local tt = dfhack.maps.getTileType(px, py, pz)
local shape = tt and df.tiletype_shape[df.tiletype.attrs[tt].shape] or '?'
local mat = tt and df.tiletype_material[df.tiletype.attrs[tt].material] or '?'
local des = dfhack.maps.getTileFlags(px, py, pz)

local anchor_z = pz
local af = io.open(u.fortpath('state/anchor'), 'r')
if af then
    local a = af:read('*a'); af:close()
    anchor_z = tonumber(a:match('%-?%d+,%-?%d+,(%-?%d+)')) or pz
end

print('WHERE THEY ARE:')
if des and des.outside then
    print('  above ground, out in the open')
    local w = df.global.current_weather
    local wx = w and w[2] and w[2][2]
    local wname = wx and df.weather_type[wx] or 'None'
    if wname == 'Rain' then print('  it is raining on them')
    elseif wname == 'Snow' then print('  snow is falling')
    else print('  the sky is clear') end
else
    local depth = anchor_z - pz
    if depth > 0 then
        print('  underground, ' .. depth .. ' level(s) below the fortress entrance')
    else
        print('  indoors, on the entrance level')
    end
    print(des and des.light and '  there is daylight reaching this spot'
          or '  it is dark here but for whatever they carry')
end

local GROUND = {SOIL='bare soil', GRASS_LIGHT='thin grass', GRASS_DARK='dark grass',
                STONE='bare stone', LAVA_STONE='cooled lava stone', MINERAL='ore-streaked stone',
                FROZEN_LIQUID='ice', ASHES='ashes', DRIFTWOOD='driftwood', PLANT='undergrowth'}
local floor = GROUND[mat] or mat:lower():gsub('_', ' ')
if shape == 'STAIR_UP' or shape == 'STAIR_DOWN' or shape == 'STAIR_UPDOWN' then
    print('  standing on carved stairs of ' .. floor)
else
    print('  standing on ' .. floor)
end

local nearest, ndist
for _, b in ipairs(df.global.world.buildings.all) do
    if b.z == pz then
        local d = math.abs(b.x1 - px) + math.abs(b.y1 - py)
        if d <= 15 and (not ndist or d < ndist) then
            nearest, ndist = df.building_type[b:getType()], d
        end
    end
end
if nearest then
    print(string.format('  nearest structure: %s, about %d paces away', nearest, ndist))
end

local folk, beasts = {}, 0
for _, x in ipairs(df.global.world.units.active) do
    if x.id ~= unit.id and x.pos.z == pz and dfhack.units.isAlive(x) then
        local d = math.abs(x.pos.x - px) + math.abs(x.pos.y - py)
        if d <= 10 then
            if dfhack.units.isCitizen(x) then
                if #folk < 4 then
                    folk[#folk + 1] = dfhack.units.getReadableName(x):gsub(',.*', '') .. ' (' .. d .. ')'
                end
            else beasts = beasts + 1 end
        end
    end
end
if #folk > 0 then print('  within earshot: ' .. table.concat(folk, ', ')) end
if beasts > 0 then print('  also ' .. beasts .. ' animal(s) milling about') end

local trees, water = 0, 0
for _, pl in ipairs(df.global.world.plants.all) do
    if pl.tree_info and pl.pos.z == pz
       and math.abs(pl.pos.x - px) <= 8 and math.abs(pl.pos.y - py) <= 8 then trees = trees + 1 end
end
for x = px - 6, px + 6 do
    for y = py - 6, py + 6 do
        local t2 = dfhack.maps.getTileType(x, y, pz)
        if t2 then
            local m2 = df.tiletype_material[df.tiletype.attrs[t2].material]
            if m2 == 'BROOK' or m2 == 'POOL' or m2 == 'RIVER' then water = water + 1 end
        end
    end
end
if trees > 0 then print('  ' .. trees .. ' tree(s) within sight') end
if water > 0 then print('  water close by') end

print('LATELY FEELING:')
local ems = soul.personality.emotions
local seen, shown = {}, 0
for i = #ems - 1, 0, -1 do
    local em = ems[i]
    local et = df.emotion_type[em.type]
    local th = df.unit_thought_type[em.thought]
    if et and th and et ~= 'ANYTHING' and th ~= 'None' then
        local key = et .. th
        if not seen[key] then
            seen[key] = true
            shown = shown + 1
            print(string.format('  %s because of: %s', et:lower(), th))
            if shown >= 10 then break end
        end
    end
end
if shown == 0 then print('  (nothing much)') end
