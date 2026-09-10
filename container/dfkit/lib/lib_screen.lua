-- shared: render screen to text
function SCREEN()
  local map = {[179]='|',[186]='|',[196]='-',[205]='=',[218]='+',[191]='+',[192]='+',[217]='+',
    [201]='+',[187]='+',[200]='+',[188]='+',[195]='+',[180]='+',[194]='+',[193]='+',[197]='+',
    [204]='+',[185]='+',[203]='+',[202]='+',[206]='+',[176]=':',[177]=':',[178]='#',[219]='#',
    [26]='>',[27]='<',[24]='^',[25]='v',[254]='*',[7]='o',[15]='*',[249]='.',[250]='.'}
  local w, h = dfhack.screen.getWindowSize()
  local rows = {}
  for y = 0, h - 1 do
    local line = {}
    for x = 0, w - 1 do
      local ok, pen = pcall(dfhack.screen.readTile, x, y)
      local ch = (ok and pen and pen.ch) or 32
      local c
      if ch >= 32 and ch <= 126 then c = string.char(ch)
      elseif map[ch] then c = map[ch]
      else c = ' ' end
      line[#line+1] = c
    end
    rows[#rows+1] = (table.concat(line):gsub('%s+$',''))
  end
  -- trim trailing blank lines
  while #rows > 0 and rows[#rows] == '' do table.remove(rows) end
  return rows
end
