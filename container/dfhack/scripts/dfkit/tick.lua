-- A MONOTONIC clock, not the one DF keeps.
--
-- cur_year_tick counts within the year and resets to 0 every 1st Granite, so a
-- run that crosses New Year's sees the clock go BACKWARDS: `dfk run 7` once
-- reported "the fortress moved -364785 tick(s) [400705 -> 35920]" about a
-- fortress that had just lived through a year and a week. Its wait loop also
-- never reaches a target past the boundary, so it burns the full window first.
-- Folding the year in costs nothing and the number is only ever compared with
-- itself.
if not dfhack.isMapLoaded() then print('-1') return end
print(df.global.cur_year * 403200 + df.global.cur_year_tick)  -- 336 days x 1200
