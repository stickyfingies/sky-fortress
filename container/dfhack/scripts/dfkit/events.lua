-- New in-game events since the last call. THIS IS THE NARRATIVE SOURCE OF TRUTH.
-- Usage: dfkit/events [all]
local u = reqscript('dfkit/util')
if not u.require_fort() then return end

local CURSOR = u.fortpath('state/report_cursor')
local args = {...}
local show_all = (args[1] == 'all')

local since = 0
if not show_all then
    local f = io.open(CURSOR, 'r')
    if f then since = tonumber(f:read('*a')) or 0; f:close() end
end

local st = df.global.world.status
local shown, maxid = 0, since
for _, r in ipairs(st.reports) do
    if r.id > maxid then maxid = r.id end
    if r.id > since then
        local txt = u.clean(r.text)
        if #txt > 0 then
            local day = math.floor((r.time % 33600) / 1200) + 1
            print(string.format('[y%d d%d] %s', r.year, day, txt))
            shown = shown + 1
        end
    end
end

if shown == 0 then print('(nothing new happened)') end

local f = io.open(CURSOR, 'w')
if f then f:write(tostring(maxid)); f:close() end
