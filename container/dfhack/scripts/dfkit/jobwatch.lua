-- jobwatch -- record what each dwarf started and finished since the last call.
--
-- Everything that happens in this fortress is done by a named dwarf. Sampling
-- who is doing what, repeatedly, turns the simulation into a stream of small
-- events attached to people — which is both the truth and the story.
--
-- Appends to the fortress's own state/jobfeed.txt. `dfk run` samples this every second
-- while time is passing, so the narration is grounded in observed work rather
-- than reconstructed afterwards.
local u = reqscript('dfkit/util')
-- require_fort(), not a bare isMapLoaded() check. This was the one ungated
-- writer under fortpath(): it asked whether A fortress was loaded and never
-- whether it was THIS one, so with a second fortress open it appended one
-- fortress's work to another's feed without a word (EXECUTIVE-CORE.md 11.2).
if not u.require_fort() then return end

local SNAP = u.fortpath('state/jobsnap.txt')
local FEED = u.fortpath('state/jobfeed.txt')

local MONTHS = {'Granite','Slate','Felsite','Hematite','Malachite','Galena',
                'Limestone','Sandstone','Timber','Moonstone','Opal','Obsidian'}
local t = df.global.cur_year_tick
local mi = math.min(math.floor(t / 33600) + 1, 12)
local when = string.format('%d %s', math.floor((t % 33600) / 1200) + 1, MONTHS[mi])

-- previous snapshot: unit_id -> caption
local prev = {}
local f = io.open(SNAP, 'r')
if f then
    for line in f:lines() do
        local id, cap = line:match('^(%d+)\t(.*)$')
        if id then prev[tonumber(id)] = cap end
    end
    f:close()
end

local cur, names = {}, {}
for _, unit in ipairs(df.global.world.units.active) do
    if dfhack.units.isCitizen(unit) and dfhack.units.isAlive(unit) then
        local j = unit.job.current_job
        local cap = 'idle'
        if j then
            local a = df.job_type.attrs[j.job_type]
            cap = (a and a.caption) or tostring(df.job_type[j.job_type])
        end
        cur[unit.id] = cap
        names[unit.id] = dfhack.units.getReadableName(unit)
    end
end

local out = io.open(FEED, 'a')
if not out then
    -- Never fail silently here. A feed that cannot be written looks exactly
    -- like a fortress where nothing happened.
    dfhack.printerr('DFKIT-ERROR: cannot append to ' .. FEED ..
                    ' (check ownership; DF runs as the dwarf user)')
end
if out then
    for id, cap in pairs(cur) do
        local was = prev[id]
        if was ~= nil and was ~= cap then
            -- only report real work, not the churn of going idle and back
            if cap ~= 'idle' then
                out:write(string.format('%s\t%s\t%s\n', when, names[id], cap))
            elseif was ~= 'idle' then
                out:write(string.format('%s\t%s\tfinished %s\n', when, names[id], was))
            end
        end
    end
    out:close()
end

local s = io.open(SNAP, 'w')
if s then
    for id, cap in pairs(cur) do s:write(id .. '\t' .. cap .. '\n') end
    s:close()
end
