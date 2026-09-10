-- toplevel -- back out to the plain map view.
--
-- DF does not advance time while a menu, sheet or alert is on top, so a run
-- started from inside the trade depot screen sits frozen with pause_state false
-- and the clock never moves. Anything that expects time to pass must come back
-- here first.
local gui = reqscript('dfkit/gui')
local before = gui.focus()
local n = 0
for _ = 1, 6 do
    local f = gui.focus()
    if f == 'dwarfmode/Default' then break end
    require('gui').simulateInput(dfhack.gui.getCurViewscreen(), df.interface_key.LEAVESCREEN)
    n = n + 1
end
print('closed ' .. n .. ' screen(s); focus was ' .. before .. ', now ' .. gui.focus())
