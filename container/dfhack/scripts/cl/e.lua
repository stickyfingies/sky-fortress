-- Read Lua from a file and execute it against the live game.
--   dfhack-run cl/e [path]     (default /tmp/dfin.lua)
-- The path is an argument so concurrent callers can use private files; a single
-- shared path lets two callers clobber each other and run the wrong code.
local args = {...}
local IN = args[1] or '/tmp/dfin.lua'
local f = io.open(IN, 'r')
if not f then print('ERROR: cannot open ' .. IN) return end
local code = f:read('*a'); f:close()
local function p(...)
    local n, t = select('#', ...), {}
    for i = 1, n do t[i] = tostring((select(i, ...))) end
    print(table.concat(t, '\t'))
end
local env = setmetatable({p = p}, {__index = _ENV})
local fn, err = load(code, 'dfin', 't', env)
if not fn then print('COMPILE ERROR: ' .. tostring(err)) return end
local ok, rerr = pcall(fn)
if not ok then print('RUNTIME ERROR: ' .. tostring(rerr)) end
