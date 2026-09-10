-- Let time run.
local u = reqscript('dfkit/util')
if not u.require_fort() then return end
df.global.pause_state = false
print('RUNNING tick=' .. df.global.cur_year_tick)
