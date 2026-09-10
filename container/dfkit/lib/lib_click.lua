function FIND(text)
  local rows = SCREEN()
  for y, r in ipairs(rows) do
    local s = r:find(text, 1, true)
    if s then return math.floor(s - 1 + #text / 2), y - 1, r end
  end
  return nil
end
function CLICK(x, y)
  local gps, en = df.global.gps, df.global.enabler
  gps.mouse_x, gps.mouse_y = x, y
  gps.precise_mouse_x = x * gps.tile_pixel_x
  gps.precise_mouse_y = y * gps.tile_pixel_y
  en.mouse_lbut, en.mouse_lbut_down = 1, 1
  require('gui').simulateInput(dfhack.gui.getCurViewscreen(), '_MOUSE_L')
  en.mouse_lbut, en.mouse_lbut_down, en.mouse_lbut_lift = 0, 0, 0
end
function CLICKTEXT(text)
  local x, y, r = FIND(text)
  if not x then p('!! text not found: ' .. text) return false end
  p(('click "%s" at %d,%d  [%s]'):format(text, x, y, r:gsub('^%s+','')))
  CLICK(x, y)
  return true
end
