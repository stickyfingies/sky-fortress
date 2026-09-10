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
if not dfhack.isMapLoaded() or not dfhack.world.isFortressMode() then
    print('SITE-NOFORT')
    return
end
if not u.check_site() then return end     -- prints DFKIT-ERROR itself
print('SITE-OK ' .. u.site_key(u.site_identity()))
