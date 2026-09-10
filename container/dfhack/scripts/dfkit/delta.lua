-- delta -- what has changed in the world since this was last called.
--
-- This is the narrator's entire diet. It deliberately does NOT include anything
-- the agent said or intended: a narrator fed only game facts cannot fabricate,
-- which turns "embellish freely, fabricate never" from an instruction into an
-- architecture. See /opt/JOURNAL.md.
--
-- Cursors are PER CONSUMER: `dfk delta narrator` and `dfk delta builder` each
-- keep their own position. A single shared cursor means whoever reads first
-- silently eats everyone else's news - which happened, twice, to `dfk events`
-- and then again here while debugging a "silent" narrator.
local u = reqscript('dfkit/util')
if not u.require_fort() then print('NOCHANGE') return end

local args = {...}
local who = (args[1] or 'default'):gsub('[^%w_-]', '')
if who == '' then who = 'default' end

local BASE   = u.fortpath('state/delta-' .. who)
local CURSOR = BASE .. '.cursor'
local SNAP   = BASE .. '.snap'
local FEEDPOS= BASE .. '.feedpos'
local FEED   = u.fortpath('state/jobfeed.txt')

local function read(path)
    local f = io.open(path, 'r')
    if not f then return nil end
    local s = f:read('*a'); f:close(); return s
end
local function write(path, s)
    local f = io.open(path, 'w')
    if f then f:write(s); f:close() end
end

local lines = {}
local setbacks = {}
local changed = false

local d = u.gamedate()
lines[#lines + 1] = 'DATE: ' .. d.text

-- 1. announcements the game made
local since = tonumber(read(CURSOR) or '') or 0
local maxid = since
local events = {}
for _, r in ipairs(df.global.world.status.reports) do
    if r.id > maxid then maxid = r.id end
    if r.id > since then
        local t = u.clean(r.text)
        if #t > 0 and not u.is_combat_spam(t) then
            -- A cancellation is not noise: it is the fortress wanting something
            -- and being stopped, usually by its own dwarves competing for the
            -- same barrel or bed. That friction is the story (see /opt/CLAUDE.md
            -- on the execution gap), so it gets its own section rather than
            -- being buried between a yak birth and the weather.
            local who, job, why = t:match('^(.-) cancels ([^:]+): (.+)$')
            if who then
                setbacks[#setbacks + 1] = string.format('%s wanted to %s but: %s',
                    who, job, (why:gsub('%s+$', '')))
            else
                events[#events + 1] = t
            end
        end
    end
end
write(CURSOR, tostring(maxid))
if #events > 0 then
    changed = true
    lines[#lines + 1] = 'EVENTS:'
    for i = math.max(#events - 12, 1), #events do
        lines[#lines + 1] = '  ' .. events[i]:sub(1, 160)
    end
end
if #setbacks > 0 then
    changed = true
    lines[#lines + 1] = 'THINGS THAT GOT IN EACH OTHER\'S WAY:'
    for i = math.max(#setbacks - 8, 1), #setbacks do
        lines[#lines + 1] = '  ' .. setbacks[i]:sub(1, 180)
    end
end

-- 2. which named dwarves picked up or finished work.
-- The feed is append-only and is never cleared here; each consumer remembers how
-- far it had read, so two readers cannot starve each other.
local feed = read(FEED) or ''
local all = {}
for line in feed:gmatch('[^\n]+') do all[#all + 1] = line end
local seen = tonumber(read(FEEDPOS) or '') or 0
if seen > #all then seen = 0 end          -- feed was rotated under us
if #all > seen then
    local work = {}
    for i = seen + 1, #all do
        local when, name, what = all[i]:match('^([^\t]*)\t([^\t]*)\t(.*)$')
        if name then work[#work + 1] = string.format('  %s: %s (%s)', name, what, when) end
    end
    if #work > 0 then
        changed = true
        lines[#lines + 1] = 'DWARVES AT WORK:'
        for i = math.max(#work - 14, 1), #work do lines[#lines + 1] = work[i] end
    end
end
write(FEEDPOS, tostring(#all))

-- 3. the numbers that matter, reported only when they move
local cits = u.citizens()
local food, drink = 0, 0
for _, it in ipairs(df.global.world.items.all) do
    if not it.flags.trader and not it.flags.garbage_collect then
        local t = it:getType()
        if t == df.item_type.DRINK then drink = drink + it:getStackSize()
        elseif t == df.item_type.PLANT or t == df.item_type.FISH
            or t == df.item_type.MEAT or t == df.item_type.CHEESE then
            food = food + it:getStackSize()
        end
    end
end
local dead = 0
local my_civ = df.global.plotinfo.civ_id
for _, x in ipairs(df.global.world.units.all) do
    if not dfhack.units.isAlive(x) and x.civ_id == my_civ and dfhack.units.isDwarf(x) then
        dead = dead + 1
    end
end

local cur = string.format('%d,%d,%d,%d', #cits, food, drink, dead)
local prev = read(SNAP)
if prev and prev ~= cur then
    local pc, pf, pd, pdd = prev:match('(%d+),(%d+),(%d+),(%d+)')
    local function shift(label, old, new)
        old, new = tonumber(old), tonumber(new)
        if old ~= new then
            changed = true
            lines[#lines + 1] = string.format('  %s: %d -> %d', label, old, new)
        end
    end
    lines[#lines + 1] = 'CHANGED:'
    shift('population', pc, #cits)
    shift('food', pf, food)
    shift('drink', pd, drink)
    shift('dwarves dead', pdd, dead)
end
write(SNAP, cur)

if not changed then print('NOCHANGE') return end
print(table.concat(lines, '\n'))
