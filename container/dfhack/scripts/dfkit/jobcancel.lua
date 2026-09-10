-- Cancel a queued job without leaving the building pointing at freed memory.
--
--   dfhack-run dfkit/jobcancel <building_id> [index]
--   dfhack-run dfkit/jobcancel --job <job_id>
--
-- WHY THIS EXISTS. `dfhack.job.removeJob(j)` unlinks the job from its building
-- by following the job's OWN general_ref (BUILDING_HOLDER) back to the building.
-- A job that carries that ref is cleaned up correctly - verified on a live
-- game-created ConstructBuilding job, #jobs 1 -> 0. A job that does NOT carry
-- it (one built by hand, or one DF has already half-detached) is freed while the
-- building's `jobs` vector keeps the pointer. The next frame that draws that
-- building's Tasks tab dereferences freed memory and DF dies inside the render
-- thread, which is why the crash never points at the code that caused it.
--
-- So: remove, then CHECK the vector actually shrank, and erase the stale entry
-- if it did not. `erase` moves no memory - it only drops the pointer slot - so
-- it cannot itself create the condition it is repairing.
--
-- See /opt/JOURNAL.md 60 and 62.

local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local args = {...}

-- Address of what a pointer slot HOLDS, without dereferencing the pointee.
-- df.sizeof returns (size, address).
local function addr(o)
    if not o then return nil end
    local ok, _, a = pcall(df.sizeof, o)
    return ok and a or nil
end

local bld, idx

if args[1] == '--job' then
    local jid = tonumber(args[2])
    if not jid then
        print('DFKIT-ERROR: --job needs a job id')
        return
    end
    local link = df.global.world.jobs.list.next
    local job
    while link do
        if link.item and link.item.id == jid then job = link.item break end
        link = link.next
    end
    if not job then
        print('DFKIT-ERROR: no job with id ' .. jid)
        return
    end
    for _, r in ipairs(job.general_refs) do
        if df.general_ref_type[r:getType()] == 'BUILDING_HOLDER' then
            bld = df.building.find(r.building_id)
        end
    end
    if not bld then
        -- No holder ref: removeJob has nothing to unlink through, and no
        -- building vector to repair either. Refuse rather than guess.
        print(string.format(
            'DFKIT-ERROR: job %d has no BUILDING_HOLDER ref - it is detached ' ..
            'from every building. Cancelling it is not the repair; see ' ..
            '`dfk doctor` for detached jobs.', jid))
        return
    end
    for i = 0, #bld.jobs - 1 do
        if bld.jobs[i].id == jid then idx = i break end
    end
    if not idx then
        print(string.format(
            'DFKIT-ERROR: job %d names building %d as its holder, but that ' ..
            'building does not list it. The link is already broken both ways.',
            jid, bld.id))
        return
    end
else
    local bid = tonumber(args[1])
    if not bid then
        print('DFKIT-ERROR: usage: dfk cancel <building id> [slot]   |   dfk cancel --job <job id>')
        return
    end
    bld = df.building.find(bid)
    if not bld then
        print('DFKIT-ERROR: no building with id ' .. bid)
        return
    end
    idx = tonumber(args[2]) or 0
    if idx < 0 or idx >= #bld.jobs then
        print(string.format('DFKIT-ERROR: building %d has %d job(s); no index %d',
                            bid, #bld.jobs, idx))
        return
    end
end

local job   = bld.jobs[idx]
local jid   = job.id
local jtype = tostring(df.job_type[job.job_type])
local want  = addr(job)
local before = #bld.jobs

dfhack.job.removeJob(job)

local after = #bld.jobs
local erased = false

if after == before then
    -- Nothing was unlinked. The slot at idx still holds the pointer we just
    -- freed. Confirm that before touching it: if the address moved, something
    -- else changed the vector and erasing would drop the wrong job.
    local still = addr(bld.jobs[idx])
    if want and still and still ~= want then
        print(string.format(
            'DFKIT-ERROR: building %d job list changed underneath us ' ..
            '(slot %d is no longer job %d). Nothing erased.', bld.id, idx, jid))
        return
    end
    bld.jobs:erase(idx)
    erased = true
    after = #bld.jobs
end

print(string.format('CANCELLED job %d (%s) from building %d: jobs %d -> %d%s',
                    jid, jtype, bld.id, before, after,
                    erased and '  [STALE ENTRY ERASED - job had no holder ref]' or ''))
