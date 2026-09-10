local u = reqscript('dfkit/util')
if not u.require_fort() then return end
df.global.pause_state = true
print('PAUSED tick=' .. df.global.cur_year_tick)
