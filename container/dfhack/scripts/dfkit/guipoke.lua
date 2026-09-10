-- guipoke [buttons|focus|click <label>|flow <label>|<label>...] -- inspect or
-- drive whatever screen is up. Clicks are verified: if the interface does not
-- respond, you are told what was tried instead of being told it worked.
local gui = reqscript('dfkit/gui')
local args = {...}
local what = args[1] or 'buttons'

if what == 'clickhere' then
    -- Click wherever the REAL pointer is, without touching gps.mouse_*.
    -- `dfk gui hover` puts the pointer on a cell with xdotool; this confirms it.
    -- Setting the position here would undo the hover it is meant to act on.
    gui.click_here()
    print('clicked at ' .. df.global.gps.mouse_x .. ',' .. df.global.gps.mouse_y ..
          '  focus: ' .. gui.focus())
    return
end

if what == 'dismiss' then
    -- Must be its own invocation: the rendered screen does not refresh until the
    -- next frame, so dismissing and then searching in one call reads stale tiles.
    print('dismissed ' .. gui.dismiss_overlays() .. ' popup(s)')
    return
end

if what == 'screen' then
    -- The screen as numbered text rows. DF highlights whatever the cursor is
    -- over, so driving a list means knowing which row is where - and `buttons`
    -- only finds labelled controls, not rows. Without this the agent cannot see
    -- a task menu at all, and the last one to need it wrote this exact five-line
    -- wrapper around gui.screen() as its own script. See /opt/JOURNAL.md 58.
    local rows = gui.screen()
    print('FOCUS: ' .. gui.focus())
    for i, r in ipairs(rows) do
        print(string.format('%02d|%s', i - 1, r))
    end
    return
end

if what == 'building' then
    -- Select a building and open its menu. gui.click_building() steps around
    -- dwarves standing on the tile it wants to click, which is why this is not
    -- just `gui pick <x> <y>` on the building's centre.
    local want = args[2]
    if not want then
        qerror('usage: guipoke building <id|type>   e.g. 12, or Still')
    end
    local target, matches = nil, {}
    for _, b in ipairs(df.global.world.buildings.all) do
        local id = tostring(b.id)
        local kind = ''
        if df.building_workshopst:is_instance(b) then
            kind = tostring(df.workshop_type[b.type] or '')
        end
        if id == want then
            target = b
            break
        elseif kind ~= '' and kind:lower() == want:lower() then
            matches[#matches + 1] = b
        end
    end
    -- Named rather than numbered means there may be several. Say so and name
    -- the ids instead of silently picking one: this fortress has five stills
    -- and only one of them has any jobs.
    if not target and #matches == 1 then target = matches[1] end
    if not target and #matches > 1 then
        local ids = {}
        for _, b in ipairs(matches) do ids[#ids + 1] = tostring(b.id) end
        qerror('DFKIT-ERROR: ' .. #matches .. ' match "' .. want ..
               '" - pick one by id: ' .. table.concat(ids, ' '))
    end
    if not target then
        qerror('DFKIT-ERROR: no building matching "' .. want .. '"')
    end
    local ok, msg = gui.click_building(target)
    if not ok then qerror('DFKIT-ERROR: ' .. tostring(msg)) end
    print('selected building ' .. target.id .. ': ' .. tostring(msg))
    print('FOCUS: ' .. gui.focus())
    return
end

if what == 'focus' then
    print(gui.focus())
elseif what == 'buttons' then
    print('FOCUS: ' .. gui.focus())
    local b = gui.buttons()
    if #b == 0 then print('(no labelled controls detected)') end
    for _, x in ipairs(b) do print('  ' .. x) end
elseif what == 'click' then
    local label = table.concat({table.unpack(args, 2)}, ' ')
    if label == '' then print('DFKIT-ERROR: usage: dfk gui click <label>') return end
    local ok, msg = gui.activate(label)
    print(ok and msg or ('DFKIT-ERROR: ' .. msg))
elseif what == 'flow' then
    local labels = {table.unpack(args, 2)}
    if #labels == 0 then print('DFKIT-ERROR: usage: dfk gui flow <label> [<label>...]') return end
    local ok, log = gui.flow(labels)
    print(ok and 'FLOW COMPLETE:' or 'DFKIT-ERROR: flow stopped:')
    print(log)
else
    print('DFKIT-ERROR: usage: dfk gui [buttons|focus|click <label>|flow <l1> <l2> ...]')
end
