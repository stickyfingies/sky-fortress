-- The live game screen, as characters plus colours.
--
-- DF Classic renders to a grid of coloured glyphs, so the "real" view is not a
-- screenshot - it is this. Two lines per row: the text (CP437 mapped to UTF-8),
-- then one hex digit of foreground and one of background per cell. Compact
-- enough to poll, and read-only: it touches nothing in the game.
local g = reqscript('dfkit/gui')
local HEX = '0123456789abcdef'
local w, h = dfhack.screen.getWindowSize()
print(string.format('SCREEN %d %d', w, h))
for y = 0, h - 1 do
    local text, col = {}, {}
    for x = 0, w - 1 do
        local ok, pen = pcall(dfhack.screen.readTile, x, y)
        local ch, fg, bg, bold = 32, 7, 0, false
        if ok and pen then
            ch = pen.ch or 32
            fg = pen.fg or 7
            bg = pen.bg or 0
            bold = pen.bold and true or false
        end
        text[#text + 1] = g.glyph(ch)
        local f = (fg % 8) + (bold and 8 or 0)
        col[#col + 1] = HEX:sub(f + 1, f + 1) .. HEX:sub((bg % 16) + 1, (bg % 16) + 1)
    end
    print(table.concat(text))
    print(table.concat(col))
end
