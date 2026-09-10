-- Does the loaded game match the fortress the harness state describes?
--
-- The Lua verbs get this free via util.require_fort(). This exists for the bash
-- side: `dfk` verbs that drive DFHack plugins directly (buildingplan, quickfort)
-- never touch require_fort, so without an explicit gate they would happily read
-- and change whichever fortress happens to be loaded. See /opt/JOURNAL.md 37.
--
-- It also carries the KEY back, because the bash side needs the same answer to
-- resolve `fortpath` and asking twice would mean two round trips for one fact
-- -- and, worse, two chances to disagree (EXECUTIVE-CORE.md 11.6).
local u = reqscript('dfkit/util')
-- check_site() BEFORE the map check, and the order carries a meaning. With a
-- turn pinned to a fortress the player has since left, SITE-NOFORT is a true
-- statement about the game and a misleading one about the turn -- and it is the
-- answer that WOULD be given, because at the title screen there is no identity
-- to disagree with. check_site() is the only thing that knows a turn is owed a
-- fortress, so it gets asked first (EXECUTIVE-CORE.md 11.6).
if not u.check_site() then return end     -- prints DFKIT-ERROR itself
if not dfhack.isMapLoaded() or not dfhack.world.isFortressMode() then
    print('SITE-NOFORT')
    return
end
-- The live key, which check_site() has just reconciled with the pin if there is
-- one -- so with a turn running this IS the pinned key, and the bash side that
-- reads it cannot end up naming a fortress the turn did not claim.
print('SITE-OK ' .. u.site_key(u.site_identity()))
