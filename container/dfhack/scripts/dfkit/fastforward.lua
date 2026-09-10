-- Raise/restore DF's frame cap so `dfk run` does not take minutes of real time.
local args = {...}
local target = tonumber(args[1]) or 100
df.global.enabler.fps = target + 0.0
local ok = pcall(function() df.global.init.fps_cap = target end)
print('fps=' .. tostring(df.global.enabler.fps))
