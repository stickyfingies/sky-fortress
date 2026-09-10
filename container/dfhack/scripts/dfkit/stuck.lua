-- What the fortress keeps trying and failing to do, in DF's own words.
--
-- When a job cannot start, DF says exactly why - "cancels Brew drink from
-- plant: Needs empty food storage barrel." - and then throws the message into
-- the announcement stream where it scrolls away. A fortress can spend a season
-- failing the same job every few days while every status readout looks fine:
-- the workshop is built, the order is valid, the ingredients are in the larder.
--
-- Guessing at that from the outside produces confident nonsense (a play turn
-- once concluded brewing was "broken in this game build" and that the still
-- "eats its inputs"; it needed one more barrel). So: read the announcements,
-- group the cancellations, and report the reason verbatim. See /opt/JOURNAL.md 48.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local args = {...}
local look_back = tonumber(args[1] or '400') or 400

local counts, order, whom = {}, {}, {}
local reps = df.global.world.status.reports
for i = #reps - 1, math.max(0, #reps - look_back), -1 do
    local t = u.clean(reps[i].text)
    -- "<dwarf>, <profession> cancels <job>: <reason>"
    local who, job, why = t:match('^(.-) cancels ([^:]+): (.+)$')
    if job then
        why = why:gsub('%s+$', '')
        local key = job .. ' || ' .. why
        if not counts[key] then counts[key] = 0; order[#order + 1] = key end
        counts[key] = counts[key] + 1
        whom[key] = whom[key] or who
    end
end

-- suspended jobs are the other way work quietly stops
local susp = 0
for _, j in ipairs(df.global.world.jobs.list) do
    if j.item and j.item.flags and j.item.flags.suspend then susp = susp + 1 end
end

if #order == 0 then
    print('NOTHING STUCK: no job cancellations in the last ' .. look_back .. ' announcements.')
else
    print('JOBS THAT KEEP FAILING (the game\'s own reason, most recent first):')
    for _, key in ipairs(order) do
        local job, why = key:match('^(.-) || (.+)$')
        print(string.format('  %dx  %s', counts[key], job))
        print(string.format('       -> %s', why))
        print(string.format('       (last attempt: %s)', whom[key]))
    end
    print('')
    print('These are things the fortress WANTS to do and cannot. The reason above')
    print('is what DF said, not a guess - fix that and the job will run.')
end
if susp > 0 then print('') print('SUSPENDED JOBS: ' .. susp) end
