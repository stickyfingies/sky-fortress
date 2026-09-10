-- Roster of living citizens.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end
local cits = u.citizens()
print('COUNT: ' .. #cits)
for _, c in ipairs(cits) do
    local name = dfhack.units.getReadableName(c)
    local job = 'idle'
    if c.job.current_job then
        job = df.job_type.attrs[c.job.current_job.job_type].caption or
              tostring(df.job_type[c.job.current_job.job_type])
    end
    local hurt = u.is_hurt(c)
    print(string.format('- %s | doing: %s%s', name, job,
          hurt and ' | HURT' or ''))
end
