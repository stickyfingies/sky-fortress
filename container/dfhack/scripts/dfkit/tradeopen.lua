-- Select the finished trade depot (step 1 of the trade flow).
local gui = reqscript('dfkit/gui')
gui.dismiss_overlays()
for _, b in ipairs(df.global.world.buildings.all) do
    if b:getType() == df.building_type.TradeDepot and b.construction_stage == 3 then
        -- select_building, not a map click: a synthesised click selects nothing
        -- in this DF, and this line used to report `depot: clicked 93,104` while
        -- the focus stayed on dwarfmode/Default and no sheet ever opened.
        local ok, msg = gui.select_building(b)
        print(ok and ('depot: ' .. msg) or ('DFKIT-ERROR: ' .. msg))
        return
    end
end
print('DFKIT-ERROR: no finished trade depot')
