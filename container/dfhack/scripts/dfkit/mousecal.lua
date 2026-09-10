-- Where DF currently thinks the pointer is, and how big a tile is.
-- `dfk gui hover` needs this to convert a screen cell into real pixels: it asks
-- xdotool where the pointer actually is, asks DF where it thinks it is, and
-- solves the offset. Nothing is hardcoded, so it survives a window resize.
local gps = df.global.gps
local w, h = dfhack.screen.getWindowSize()
print(string.format('CAL mouse=%d,%d tile=%d,%d win=%d,%d',
    gps.mouse_x, gps.mouse_y, gps.tile_pixel_x, gps.tile_pixel_y, w, h))
