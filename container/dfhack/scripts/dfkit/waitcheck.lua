-- waitcheck -- where one ordered building stands, for `dfk wait`.
--
-- A read and nothing else. `dfk wait` asks it once before it touches the clock
-- and again at every sample while time runs, so each answer is complete on its
-- own: one verdict, and the evidence for it in words.
--
--   dfkit/waitcheck building <x> <y> <z>          find it, and read it
--   dfkit/waitcheck id <building> <report id> <unit ids|none>
--
-- For the verb:  BUILDING <id>, REPORTS <last report id>, STATE <verdict>,
--                WORKER <unit id>
-- For the agent: SAY <text>
--
-- Waiting can change these:
--   WORKING    a dwarf holds the construction job
--   QUEUED     nobody holds it, and nothing this looked at is holding it back
--   PLANNED    buildingplan is holding it until its materials exist
--   RELEASING  suspended, and suspendmanager is running and not keeping it so
-- and cannot:
--   DONE       built
--   SUSPENDED  suspended, and nothing running will ever unsuspend it
--   HELD       suspendmanager is keeping it suspended, and says why
--   NOLABOUR   no adult citizen has the labour that takes the job
--   NOJOB      unfinished, with no construction job left to finish it
--   GONE       the building no longer exists
--   NONE       nothing stands, built or not, on that tile
--
-- NOT CHECKED: whether anyone can reach the site, and which labour builds
-- anything that is not wood. So a QUEUED that never moves is unexplained, and
-- it says what it did not look at -- an absent check must not read as a passed
-- one.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local args = {...}
local bp = require('plugins.buildingplan')
local sm = require('plugins.suspendmanager')

local CAPTION = df.job_type.attrs.ConstructBuilding.caption
local says = {}
local function say(fmt, ...) says[#says + 1] = string.format(fmt, ...) end

local function describe(bld)
    local ok, name = pcall(dfhack.buildings.getName, bld)
    name = ok and u.clean(name) or ''
    if name == '' then name = df.building_type[bld:getType()] end
    return string.format('%s #%d at %d,%d,%d', name, bld.id, bld.centerx, bld.centery, bld.z)
end

local function labour_name(labour)
    local attrs = df.unit_labor.attrs[labour]
    return (attrs and attrs.caption ~= '' and attrs.caption) or df.unit_labor[labour]
end

local function last_report_id()
    local reports = df.global.world.status.reports
    return #reports > 0 and reports[#reports - 1].id or -1
end

-- Cancellations of THIS job, by a dwarf seen holding it since the wait began.
-- Matched on the dwarf's name, which is how DF opens the line ("Eshtan
-- Endokrutod, Fisherdwarf cancels Construct building: Needs hatch cover."), and
-- never on the report's position, which is where that dwarf was standing
-- (/opt/JOURNAL.md 67). A dwarf who takes the job and drops it between two
-- samples is never seen, and so neither is their cancellation.
local function cancellations(since, seen)
    local names = {}
    for id in (seen or ''):gmatch('%d+') do
        local unit = df.unit.find(tonumber(id))
        local name = unit and dfhack.translation.translateName(unit.name, false)
        if name and name ~= '' then names[#names + 1] = name end
    end
    if #names == 0 then return end
    local reports, found = df.global.world.status.reports, {}
    for i = #reports - 1, 0, -1 do
        local report = reports[i]
        if report.id <= since then break end
        local text = u.clean(report.text)
        local job = text:match(' cancels ([^:]+): .+$')
        if job and job:lower() == CAPTION:lower() then
            for _, name in ipairs(names) do
                if text:sub(1, #name) == name then table.insert(found, 1, text) break end
            end
        end
    end
    for _, text in ipairs(found) do say('  cancelled: %s', text) end
end

-- WHICH LABOUR TAKES A CONSTRUCTION JOB. Not df.job_type.attrs[..].labor,
-- which is NONE for every job type in 53.16, and ConstructBuilding has no
-- skill to map through either. What has been seen: a trade depot and a
-- carpenter's workshop, both of logs, sat untaken by an idle adult with no
-- labours at all, and were taken by the same adult with Carpentry alone
-- (/opt/JOURNAL.md 67). So wood is checked against CARPENTER, and anything
-- else is reported as not checked rather than guessed.
local function needed_labour(job)
    if #job.items == 0 then return nil end
    for _, ref in ipairs(job.items) do
        if ref.item:getType() ~= df.item_type.WOOD then return nil end
    end
    return df.unit_labor.CARPENTER
end

local function read(bld)
    local what = describe(bld)
    local stage, max = bld:getBuildStage(), bld:getMaxBuildStage()
    if bld.flags.exists then
        say('%s is built.', what)
        return 'DONE'
    end
    local job, slot
    for i, j in ipairs(bld.jobs) do
        if j.job_type == df.job_type.ConstructBuilding then job, slot = j, i break end
    end
    if not job then
        say('%s is unfinished (stage %d of %d) and has no construction job, so nobody will build it.',
            what, stage, max)
        say('  Its job was cancelled or removed. Remove the building and place it again.')
        return 'NOJOB'
    end

    local worker = dfhack.job.getWorker(job)
    if worker then
        print('WORKER ' .. worker.id)
        say('%s is building %s now (stage %d of %d).', dfhack.units.getReadableName(worker), what,
            stage, max)
        return 'WORKING'
    end

    -- Before the suspension, because buildingplan's own buildings ARE suspended
    -- -- that is how it holds them -- and "nothing will unsuspend it" is false
    -- of every one of them.
    if bp.isPlannedBuilding(bld) then
        say('%s is placed but not started: buildingplan holds it until the parts it needs exist,', what)
        say('  then attaches them and lets it go. It needs:')
        -- Both lines as buildingplan's own inspector overlay shows them
        -- (plugins/buildingplan/inspectoroverlay.lua), not re-derived here.
        for i = 0, #job.job_items.elements - 1 do
            local ok, desc = pcall(bp.getDescString, bld, i)
            local okq, queue = pcall(bp.getQueuePosition, bld, i)
            if ok and desc and desc ~= '' then
                say('    %s -- %s', u.clean(desc), (not okq and 'status unknown')
                    or (queue <= 0 and 'item attached') or ('position in line: ' .. queue))
            end
        end
        say('  `dfk materials` shows what the fortress has to build with.')
        return 'PLANNED'
    end

    if job.flags.suspend then
        if sm.isEnabled() and sm.isKeptSuspended(job) then
            say('%s is suspended, and suspendmanager is keeping it that way: %s.', what,
                u.clean(sm.suspendmanager_suspensionDescription(job)))
            return 'HELD'
        elseif sm.isEnabled() then
            say('%s is suspended; suspendmanager is running and is not keeping it so.', what)
            return 'RELEASING'
        end
        -- The flag does not say who set it. DF sets it on a construction it
        -- could not carry on with; a player or a tool can too.
        say('%s is suspended, and nothing running will ever unsuspend it.', what)
        say('  DF suspends a construction it could not carry on with; `dfk stuck` gives')
        say('  DF\'s reason when one was recorded, and unsuspending without fixing that')
        say('  only suspends it again. To let dwarves take it:')
        say('    dfk raw lua "df.building.find(%d).jobs[%d].flags.suspend=false"', bld.id, slot)
        return 'SUSPENDED'
    end

    local labour = needed_labour(job)
    if not labour then
        say('%s is waiting for a dwarf to take it (stage %d of %d).', what, stage, max)
        say('  Not checked: which labour builds it (only wooden buildings are checked), and')
        say('  whether anyone can reach it.')
        return 'QUEUED'
    end
    local lname, adults, holders = labour_name(labour), {}, {}
    for _, unit in ipairs(u.citizens()) do
        if dfhack.units.isAdult(unit) then
            adults[#adults + 1] = unit
            if unit.status.labors[labour] then holders[#holders + 1] = unit end
        end
    end
    if #holders == 0 then
        say('%s is waiting for a dwarf with %s enabled, and no adult has it.', what, lname)
        say('  It is built of wood. In the harness\'s own tests a wooden building sat untaken')
        say('  by an idle adult with no labours, and was taken once that adult had %s.', lname)
        if #adults == 0 then say('  There is no adult in the fortress to give it to.') end
        for _, unit in ipairs(adults) do
            say('  To give it to %s:', dfhack.units.getReadableName(unit))
            say('    dfk raw lua "df.unit.find(%d).status.labors.%s=true"', unit.id,
                df.unit_labor[labour])
        end
        return 'NOLABOUR'
    end
    say('%s is waiting for a dwarf to take it (stage %d of %d).', what, stage, max)
    for _, unit in ipairs(holders) do
        local current = unit.job.current_job
        say('  %s has %s enabled, and is %s.', dfhack.units.getReadableName(unit), lname,
            current and ('busy: ' .. df.job_type.attrs[current.job_type].caption) or 'idle')
    end
    say('  Not checked: whether they can reach it.')
    return 'QUEUED'
end

local mode, state, since, seen = args[1]
if mode == 'building' then
    local x, y, z = tonumber(args[2]), tonumber(args[3]), tonumber(args[4])
    if not (x and y and z) then
        print('DFKIT-ERROR: usage: dfkit/waitcheck building <x> <y> <z>')
        return
    end
    if not dfhack.maps.isValidTilePos(x, y, z) then
        print(string.format('DFKIT-ERROR: %d,%d,%d is off the map', x, y, z))
        return
    end
    print('REPORTS ' .. last_report_id())
    local bld = dfhack.buildings.findAtTile(xyz2pos(x, y, z))
    if bld then
        print('BUILDING ' .. bld.id)
        state = read(bld)
    else
        state = 'NONE'
        say('Nothing is being built at %d,%d,%d, and no building stands there.', x, y, z)
        say('  `dfk pending` lists what is queued; `dfk inspect %d,%d,%d` says what is on the tile.',
            x, y, z)
    end
elseif mode == 'id' and tonumber(args[2]) and tonumber(args[3]) then
    since, seen = tonumber(args[3]), args[4]
    local bld = df.building.find(tonumber(args[2]))
    if bld then
        state = read(bld)
    else
        state = 'GONE'
        say('Building #%s no longer exists.', args[2])
    end
else
    print('DFKIT-ERROR: usage: dfkit/waitcheck building <x> <y> <z> | id <building> <report id> <unit ids|none>')
    return
end

print('STATE ' .. state)
if since and state ~= 'DONE' then cancellations(since, seen) end
for _, text in ipairs(says) do print('SAY ' .. text) end
