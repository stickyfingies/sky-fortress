-- Look for job corruption of the kinds that kill this game. Reports; fixes
-- nothing. See /opt/JOURNAL.md 60, 61, 62.
--
--   dfhack-run dfkit/jobaudit
--
-- Three findings, in descending order of how quickly they end the fortress:
--
-- DANGLING - a building's `jobs` vector holds a pointer that is not a live job.
--   DF dereferences it when it draws that building's Tasks tab, in the render
--   thread, so the crash names the renderer and never the cause. Detected by
--   ADDRESS: build the set of addresses of every job on world.jobs.list, then
--   look for building entries outside it. Never by reading a field off the
--   suspect pointer - `df.job_type[j.job_type]` on freed memory usually returns
--   something plausible, and reading it is the very dereference being guarded
--   against.
--
-- DETACHED - a job on world.jobs.list that no building holds (no BUILDING_HOLDER
--   general_ref) and that has no position (pos.x == -30000). No dwarf can ever
--   take it and no screen will ever show it. Harmless to look at, but it is the
--   residue of a job that was half-removed, and a fortress accumulating them is
--   a fortress something is mishandling.
--
-- ORDERS - a plain listing of outstanding manager orders. NOT a verdict.
--   DF 53.16 does not link a job back to the order that spawned it: every live
--   job in this fortress carries order_id = -1, so "which order is this job
--   working on" has no answer and an audit CANNOT tell a stalled order from a
--   busy one in a single snapshot. The only honest test is to read amount_left,
--   let some days pass, and read it again. Listed here so that comparison is
--   possible; judged nowhere.

local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local function addr(o)
    if not o then return nil end
    local ok, _, a = pcall(df.sizeof, o)
    return ok and a or nil
end

-- Every live job, by address. This is the only trustworthy set; anything a
-- building points at that is not in here is not a job.
local live, njobs = {}, 0
local link = df.global.world.jobs.list.next
while link do
    local j = link.item
    if j then
        njobs = njobs + 1
        local a = addr(j)
        if a then live[a] = j end
    end
    link = link.next
end

local dangling, detached, orders = {}, {}, {}

for _, b in ipairs(df.global.world.buildings.all) do
    for i = 0, #b.jobs - 1 do
        local a = addr(b.jobs[i])
        if not a or not live[a] then
            dangling[#dangling + 1] = string.format(
                'building %d slot %d holds %s, which is not a live job',
                b.id, i, a and string.format('0x%x', a) or 'an unreadable pointer')
        end
    end
end

for a, j in pairs(live) do
    local held = false
    for _, r in ipairs(j.general_refs) do
        if df.general_ref_type[r:getType()] == 'BUILDING_HOLDER' then held = true end
    end
    if not held and j.pos.x == -30000 then
        detached[#detached + 1] = {id = j.id, t = tostring(df.job_type[j.job_type])}
    end
end
table.sort(detached, function(x, y) return x.id < y.id end)

for _, o in ipairs(df.global.world.manager_orders.all) do
    if o.amount_left > 0 then
        local flags = {}
        if not o.status.validated then flags[#flags + 1] = 'NOT VALIDATED' end
        if not o.status.active then flags[#flags + 1] = 'NOT ACTIVE' end
        orders[#orders + 1] = string.format(
            'order %d %s  %d of %d left%s',
            o.id, tostring(df.job_type[o.job_type]),
            o.amount_left, o.amount_total,
            #flags > 0 and ('  [' .. table.concat(flags, ', ') .. ']') or '')
    end
end

local slots = 0
for _, b in ipairs(df.global.world.buildings.all) do slots = slots + #b.jobs end
print(string.format('JOBS: %d live, %d job slot(s) across %d building(s)',
                    njobs, slots, #df.global.world.buildings.all))

if #dangling > 0 then
    print('DANGLING: ' .. #dangling)
    for _, s in ipairs(dangling) do print('  ' .. s) end
else
    print('DANGLING: 0')
end

if #detached > 0 then
    local counts, order = {}, {}
    for _, d in ipairs(detached) do
        if not counts[d.t] then counts[d.t] = 0; order[#order + 1] = d.t end
        counts[d.t] = counts[d.t] + 1
    end
    print('DETACHED: ' .. #detached)
    for _, t in ipairs(order) do print(string.format('  %dx %s', counts[t], t)) end
else
    print('DETACHED: 0')
end

-- Informational. An order sitting here is not evidence of anything; compare
-- amount_left against a later run before concluding it is stuck.
if #orders > 0 then
    print('ORDERS OUTSTANDING: ' .. #orders)
    for _, s in ipairs(orders) do print('  ' .. s) end
else
    print('ORDERS OUTSTANDING: 0')
end
