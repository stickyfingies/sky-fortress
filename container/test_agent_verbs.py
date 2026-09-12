"""Tier 2: the verbs that change the fortress, run as the principal that calls them.

test_fortress.py runs as `dwarf`, because it restores a save and drives the game.
No turn is ever played as `dwarf`: the agent is its own uid (EXECUTIVE-CORE.md
2.4), and a verb that works for the game can refuse for the agent. `dfk dig
home`, `dfk dig deeper` and `dfk build` did exactly that. Each one wrote its
blueprint into dfhack-config/blueprints, which the game owns, and so each one
refused every call in every turn -- with the whole suite green, because the
whole suite was the game.

So these run as `agent`, against the fortress test_fortress.py left loaded, and
each is checked twice: on quickfort's own count, and on the MAP. A designation
the game does not show is not a designation.

  docker exec --user agent <box> sh -c 'umask 002; exec python3 /app/test_agent_verbs.py'
"""
import os, pwd, re, shlex, subprocess, sys
from pathlib import Path

DFK = '/usr/local/bin/dfk'
BLUEPRINTS = Path(os.environ.get('DF_ROOT', '/opt/df')) / 'dfhack-config' / 'blueprints'
fails = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  -- {detail}' if detail else ''), flush=True)
    if not ok:
        fails.append(name)


def dfk(*args):
    out = subprocess.run([DFK, *args], capture_output=True, text=True, timeout=180)
    return out.returncode, re.sub(r'\x1b\[[0-9;]*m', '', out.stdout + out.stderr)


def lua(code):
    out = subprocess.run(['/app/dfkit/lib/dfeval'], input=code + '\n',
                         capture_output=True, text=True, timeout=60)
    return out.stdout.strip()


def counted(text):
    """quickfort's tally, as explain_dig words it: marked now + could not be
    marked. Together they are every tile the blueprint reached."""
    marked = sum(int(n) for n in re.findall(r'(\d+) new tile\(s\) marked', text))
    skipped = sum(int(n) for n in re.findall(r'(\d+) tile\(s\) could not be marked', text))
    return marked, skipped


def find(code):
    """A tile Lua picked out of the fixture, or None. The checks need ground of
    a known kind, and the fixture's map is not something to hardcode into."""
    found = re.search(r'AT\s+(\d+)\s+(\d+)\s+(\d+)', lua(code))
    return tuple(int(v) for v in found.groups()) if found else None


def designation(x, y, z):
    return lua(f'print(df.tile_dig_designation[dfhack.maps.getTileFlags({x},{y},{z}).dig])')


def line(text, prefix):
    return next((l for l in text.splitlines() if l.startswith(prefix)), '')


# Shared by the searches: `ok` is a tile inside the map and off its edge, with
# nothing built on it and nothing marked; `solid` is one a mine order takes by
# the game's rules -- rock or soil, or unrevealed, where every order is taken.
SEARCH = '''
local ax, ay, az = {ax}, {ay}, {az}
local X, Y, Z = dfhack.maps.getTileSize()
local T, M = df.tiletype_shape, df.tiletype_material
local function ok(x, y, z)
  if x < 1 or y < 1 or z < 0 or x > X - 2 or y > Y - 2 or z > Z - 1 then return false end
  local f, o = dfhack.maps.getTileFlags(x, y, z)
  return f ~= nil and o.building == 0 and f.dig == df.tile_dig_designation.No
end
local function attrs(x, y, z) return df.tiletype.attrs[dfhack.maps.getTileType(x, y, z)] end
local function solid(x, y, z)
  if not ok(x, y, z) then return false end
  local a = attrs(x, y, z)
  return dfhack.maps.getTileFlags(x, y, z).hidden
      or (a.shape == T.WALL and a.material ~= M.CONSTRUCTION and a.material ~= M.TREE)
end
local function ring(r, fn)
  for x = ax - r, ax + r do for y = ay - r, ay + r do
    if math.max(math.abs(x - ax), math.abs(y - ay)) == r and fn(x, y) then return true end
  end end
end
'''


def on_the_map(cells):
    """How many of these tiles the game shows as marked for digging, or as
    already open. Either is what the verb promised; a wall with no designation
    is the one outcome that means nothing happened."""
    listed = ','.join(f'{{{x},{y},{z}}}' for x, y, z in cells)
    return int(lua(
        'local n = 0 '
        f'for _, c in ipairs({{{listed}}}) do '
        '  local tt = dfhack.maps.getTileType(c[1], c[2], c[3]) '
        '  local des = dfhack.maps.getTileFlags(c[1], c[2], c[3]) '
        '  local open = tt and df.tiletype.attrs[tt].shape ~= df.tiletype_shape.WALL '
        '  if (des and des.dig ~= df.tile_dig_designation.No) or open then n = n + 1 end '
        'end print(n)') or -1)


def inspect_and_dig(ax, ay, az):
    """`dfk inspect` and `dfk dig <kind>`: the tile in words, and any tile marked.

    What these exist to get right is the case the old wording got wrong: a mine
    order on open ground. It must be refused, say why, and name what that ground
    DOES take -- and marking that instead must show up on the map."""
    search = SEARCH.format(ax=ax, ay=ay, az=az)

    code, text = dfk('inspect')
    check('dfk inspect with no tile is refused with usage', code == 2 and 'usage' in text,
          f'rc={code}: {text.strip()[:80]}')
    code, text = dfk('inspect', '99999,1,1')
    check('dfk inspect off the map says so', code != 0 and 'off the map' in text,
          f'rc={code}: {text.strip()[:120]}')

    tiletype = lua(f'print(df.tiletype[dfhack.maps.getTileType({ax},{ay},{az})])')
    code, text = dfk('inspect', f'{ax},{ay},{az}')
    check('dfk inspect names the entrance tile as the game does',
          code == 0 and f'TILE: {ax},{ay},{az}' in text and f'[{tiletype}]' in line(text, 'IS:'),
          f'rc={code}: {line(text, "IS:")} vs {tiletype}')
    code, text = dfk('inspect', 'tile', str(ax), str(ay), str(az))
    check('and takes `tile x y z` as well', code == 0 and f'TILE: {ax},{ay},{az}' in text,
          f'rc={code}: {text.strip()[:80]}')

    hidden = find(search + '''
for z = az - 1, math.max(az - 40, 0), -1 do
  for x = math.max(ax - 40, 1), math.min(ax + 40, X - 2) do
    for y = math.max(ay - 40, 1), math.min(ay + 40, Y - 2) do
      if dfhack.maps.getTileFlags(x, y, z).hidden then print('AT', x, y, z) return end
    end
  end
end''')
    check('the fixture has unrevealed ground to inspect', hidden is not None)
    if hidden:
        secret = lua('print(df.tiletype[dfhack.maps.getTileType({},{},{})])'.format(*hidden))
        code, text = dfk('inspect', '{},{},{}'.format(*hidden))
        check('dfk inspect does not reveal what unrevealed ground is',
              code == 0 and 'UNREVEALED' in text and secret not in text and 'LIQUID:' not in text,
              f'rc={code}: {line(text, "IS:")}')

    floor = find(search + '''
for r = 8, 40 do
  if ring(r, function(x, y)
    if not ok(x, y, az) then return false end
    local f, a = dfhack.maps.getTileFlags(x, y, az), attrs(x, y, az)
    if f.hidden or f.flow_size > 0 or a.shape ~= T.FLOOR or a.material == M.CONSTRUCTION then return false end
    print('AT', x, y, az) return true
  end) then return end
end''')
    check('the fixture has open ground near the entrance', floor is not None)
    if floor:
        at = '{},{},{}'.format(*floor)
        code, text = dfk('inspect', at)
        can, cannot = line(text, 'CAN BE MARKED:'), line(text, 'CANNOT:')
        check('dfk inspect says open ground takes a channel or stairs down, and not mining',
              code == 0 and 'channel' in can and 'down-stair' in can and 'mine' not in can
              and 'mine' in cannot and 'open ground' in cannot, f'{can} / {cannot}')

        code, text = dfk('dig', 'mine', at)
        check('a mine order on open ground is refused, and names what that ground takes',
              code == 1 and 'NOTHING WAS MARKED' in text and 'open ground' in text
              and 'channel' in text, f'rc={code}: {" / ".join(text.strip().splitlines())[:240]}')
        check('and nothing was marked on the map', designation(*floor) == 'No', designation(*floor))

        code, text = dfk('dig', 'channel', at)
        check('the channel it offered is marked', code == 0 and '1 tile(s) newly marked' in text,
              f'rc={code}: {" / ".join(text.strip().splitlines())[:200]}')
        check('and the map shows a channel there', designation(*floor) == 'Channel',
              designation(*floor))
        code, text = dfk('dig', 'channel', at)
        check('marking it again leaves it alone rather than re-sending it',
              code == 0 and 'already marked' in text and 'newly' not in text,
              f'rc={code}: {" / ".join(text.strip().splitlines())[:200]}')
        code, text = dfk('inspect', at)
        check('dfk inspect shows the order on the tile', 'channel' in line(text, 'MARKED:'),
              line(text, 'MARKED:'))
        code, text = dfk('dig', 'clear', at)
        check('dfk dig clear takes it off again', code == 0 and designation(*floor) == 'No',
              f'rc={code}: {designation(*floor)}')

    box = find(search + '''
for z = az - 2, math.max(az - 20, 1), -1 do
  for r = 8, 30 do
    if ring(r, function(x, y)
      for dx = 0, 2 do for dy = 0, 2 do
        if not solid(x + dx, y + dy, z) then return false end
      end end
      print('AT', x, y, z) return true
    end) then return end
  end
end''')
    check('the fixture has a 3x3 of solid ground below the entrance', box is not None)
    if box:
        x, y, z = box
        code, text = dfk('dig', 'mine', f'{x},{y},{z}', f'{x + 2},{y + 2},{z}')
        check('dfk dig mine marks a whole box', code == 0 and '9 tile(s) newly marked' in text,
              f'rc={code}: {" / ".join(text.strip().splitlines())[:200]}')
        shown = lua(f'local n = 0 for dx = 0, 2 do for dy = 0, 2 do '
                    f'if dfhack.maps.getTileFlags({x} + dx, {y} + dy, {z}).dig == '
                    f'df.tile_dig_designation.Default then n = n + 1 end end end print(n)')
        check('and the map shows all 9 marked to be mined', shown == '9', f'{shown} of 9')

    column = find(search + '''
for z = az - 2, math.max(az - 20, 3), -1 do
  for r = 8, 30 do
    if ring(r, function(x, y)
      if not (solid(x, y, z) and solid(x, y, z - 1) and solid(x, y, z - 2)) then return false end
      print('AT', x, y, z) return true
    end) then return end
  end
end''')
    check('the fixture has three levels of solid ground in one column', column is not None)
    if column:
        x, y, z = column
        code, text = dfk('dig', 'stairs', f'{x},{y},{z}', f'{x},{y},{z - 2}')
        flight = [designation(x, y, z - i) for i in range(3)]
        check('dfk dig stairs cuts one flight: down at the top, both ways between, up at the foot',
              code == 0 and flight == ['DownStair', 'UpDownStair', 'UpStair'],
              f'rc={code}: {flight}')

    for corners in ([f'{box[0]},{box[1]},{box[2]}', f'{box[0] + 2},{box[1] + 2},{box[2]}'] if box else [],
                    [f'{column[0]},{column[1]},{column[2]}', f'{column[0]},{column[1]},{column[2] - 2}']
                    if column else []):
        if corners:
            code, text = dfk('dig', 'clear', *corners)
            check(f'and clearing {corners[0]} leaves no order behind',
                  code == 0 and 'CLEARED' in text, f'rc={code}: {text.strip()[:120]}')

    for args, want, rc in ((('dig', 'mine', '1,2'), 'usage', 2),
                           (('dig', 'tunnel', '1,2,3'), 'usage', 2),
                           (('dig', 'mine', '0,0,0', '100,100,100'), 'at most', 1),
                           (('dig', 'mine', '99999,1,1'), 'off the map', 1)):
        code, text = dfk(*args)
        check(f'`dfk {" ".join(args)}` is refused in words', code == rc and want in text,
              f'rc={code}: {text.strip()[:120]}')


def tick():
    return int(re.sub(r'\D', '', dfk('raw', 'dfkit/tick')[1]) or -1)


def suggested(text):
    """The `dfk raw lua ...` a stuck verdict offers, as argv. The test runs
    exactly what the verb printed: a suggestion that does not clear the rung it
    names should fail here, not in a turn."""
    found = re.search(r'^\s*(dfk raw lua .+)$', text, re.M)
    return shlex.split(found.group(1))[1:] if found else None


def wait_for_a_building(ax, ay, az):
    """`dfk wait building`, one rung at a time, on the fixture's own stuck depot.

    A rung that waiting cannot change must be answered BEFORE the clock moves --
    the tick is the witness -- and a building that gets built must be built on
    the MAP, not only in the verdict."""
    for args in (('wait',), ('wait', 'building', '1,2'), ('wait', 'road', '1,2,3'),
                 ('wait', 'building', '1,2,3', '--days'),
                 ('wait', 'building', '1,2,3', '--days', '0')):
        code, text = dfk(*args)
        check(f'`dfk {" ".join(args)}` is refused with usage', code == 2 and 'usage' in text,
              f'rc={code}: {text.strip()[:100]}')
    code, text = dfk('wait', 'building', '99999,1,1')
    check('dfk wait off the map says so', code == 1 and 'off the map' in text,
          f'rc={code}: {text.strip()[:100]}')

    found = re.search(r'DEPOT (\d+) (\d+) (\d+) (\d+) SM (\w+)', lua(
        'local bp = require("plugins.buildingplan") '
        'for _, b in ipairs(df.global.world.buildings.all) do '
        '  local j = #b.jobs > 0 and b.jobs[0] '
        '  if b:getType() == df.building_type.TradeDepot and not b.flags.exists and j '
        '     and j.flags.suspend and not bp.isPlannedBuilding(b) and not dfhack.job.getWorker(j) then '
        '    print(("DEPOT %d %d %d %d SM %s"):format(b.id, b.centerx, b.centery, b.z, '
        '          tostring(require("plugins.suspendmanager").isEnabled()))) break '
        '  end '
        'end'))
    check('the fixture has a trade depot suspended, unplanned and unmanaged',
          bool(found) and found.group(5) == 'false', str(found and found.groups()))
    if not found or found.group(5) != 'false':
        return
    bld = int(found.group(1))
    depot = ','.join(found.group(2, 3, 4))

    # 1. Suspended, and nothing will ever unsuspend it.
    before = tick()
    code, text = dfk('wait', 'building', depot)
    check('dfk wait on a suspended depot says nothing will unsuspend it',
          code == 5 and 'nothing running will ever unsuspend it' in text,
          f'rc={code}: {text.strip()[:160]}')
    check('and answers without moving the clock', tick() == before, f'tick {before} -> {tick()}')
    fix = suggested(text)
    if fix:
        dfk(*fix)
    check('and the command it offers unsuspends it',
          lua(f'print(df.building.find({bld}).jobs[0].flags.suspend)') == 'false', str(fix))

    # 2. Nobody has the labour. Taken from every citizen, to be given back only
    #    through what the verb offers.
    lua('for _, u in ipairs(reqscript("dfkit/util").citizens()) do '
        'u.status.labors.CARPENTER = false end')
    before = tick()
    code, text = dfk('wait', 'building', depot)
    check('dfk wait on a wooden depot with no carpenter says so',
          code == 5 and 'no adult has it' in text, f'rc={code}: {text.strip()[:160]}')
    check('and answers without moving the clock', tick() == before, f'tick {before} -> {tick()}')
    fix = suggested(text)
    if fix:
        dfk(*fix)
    check('and the command it offers gives Carpentry back',
          fix is not None and lua(f'print(df.unit.find({fix[-1].split("(")[1].split(")")[0]})'
                                  '.status.labors.CARPENTER)') == 'true', str(fix))

    # 3. Built. The fixture's one adult is on Make Barrel, and with it holds no
    #    depot for four days (JOURNAL 67) -- that is the verb reporting NOT
    #    BUILT honestly, not what this checks. So the job is set aside first.
    lua('for _, u in ipairs(reqscript("dfkit/util").citizens()) do '
        '  local j = u.job.current_job '
        '  if dfhack.units.isAdult(u) and j then j.flags.suspend = true dfhack.job.removeWorker(j, 0) end '
        'end')
    before = tick()
    code, text = dfk('wait', 'building', depot, '--days', '4')
    moved = tick() - before
    check('dfk wait lets time run until the depot is built',
          code == 0 and 'BUILT' in text, f'rc={code}: {text.strip()[:160]}')
    shown = lua(f'local b = df.building.find({bld}) '
                'print(tostring(b.flags.exists) .. " " .. b:getBuildStage() .. "/" .. b:getMaxBuildStage())')
    check('and the map shows it built', re.match(r'true (\d+)/\1$', shown) is not None, shown)
    check('and it stopped when it was built, not at the end of the days allowed',
          0 < moved < 4 * 1200, f'{moved} ticks')
    check('and, with nobody watching, it left the fortress paused',
          lua('print(df.global.pause_state)') == 'true')

    # 4. Planned. buildingplan holds every building it is still collecting for
    #    suspended, so "nothing will unsuspend it" would be false of all of them.
    code, corner = dfk('findspot', '3', '3', 'surface')
    spot = re.match(r'(\d+),(\d+),(\d+)', corner.strip())
    check('the fixture has room for a forge on the surface', bool(spot), corner.strip()[:100])
    if not spot:
        return
    x, y, z = (int(v) for v in spot.groups())
    code, text = dfk('wait', 'building', f'{x},{y},{z}')
    check('dfk wait on an empty tile says nothing is being built there',
          code == 1 and 'Nothing is being built' in text, f'rc={code}: {text.strip()[:100]}')
    dfk('build', 'smith', f'{x + 1},{y + 1},{z}')
    planned = lua(f'print(require("plugins.buildingplan").isPlannedBuilding('
                  f'dfhack.buildings.findAtTile({x + 1},{y + 1},{z})))')
    # Planned for want of building material, not of the anvil: the fixture's
    # one iron anvil attaches at once, and its logs went into the depot above.
    check('a forge with no free building material is a planned building', planned == 'true', planned)
    code, text = dfk('wait', 'building', f'{x + 1},{y + 1},{z}', '--days', '1')
    check('dfk wait on it says buildingplan is holding it, and waits the day out',
          code == 6 and 'buildingplan holds it' in text
          and 'nothing running will ever unsuspend it' not in text,
          f'rc={code}: {text.strip()[:200]}')


def main():
    me = pwd.getpwuid(os.getuid()).pw_name
    if me != 'agent':
        print(f'This test must run as agent, not {me}: running it as anyone else is '
              'how these verbs passed while broken. Refusing.', flush=True)
        return 2

    check('the blueprints stay out of the agent\'s reach', not os.access(BLUEPRINTS, os.W_OK),
          str(BLUEPRINTS))

    code, where = dfk('where')
    found = re.search(r'ANCHOR: (\d+),(\d+),(\d+)', where)
    check('the agent can find the fortress', code == 0 and bool(found), where.strip()[:100])
    if not found:
        return 1
    ax, ay, az = (int(v) for v in found.groups())

    # First, while nothing below has queued work that competes for the one
    # adult's time: dig home would hand them a hall to mine instead.
    wait_for_a_building(ax, ay, az)

    # dig home: one stair on the surface, then a 7x4 hall on the level below.
    code, text = dfk('dig', 'home')
    check('dfk dig home runs for the agent',
          code == 0 and '(order accepted)' in text and 'cannot write' not in text,
          f'rc={code}: {" / ".join(text.strip().splitlines())[:160]}')
    # Not "== 29": in the fixture a carpenter's workshop stands on the entrance
    # tile, and quickfort passes over a tile with a building on it without
    # counting it either way -- 28 marked + 0 skipped. `dfk inspect` is what
    # showed that; this comment used to say the stair already existed, and it
    # does not. So the tally proves quickfort acted and stayed inside the
    # blueprint, and the map check below proves the 28 hall tiles -- NOT the
    # stair, which it passes only because a floor under a workshop is no wall.
    marked, skipped = counted(text)
    check('quickfort acted on the home blueprint and on nothing outside it',
          0 < marked + skipped <= 29, f'{marked} marked + {skipped} already dug')
    hall = [(ax, ay, az)] + [(ax + dx, ay + dy, az - 1) for dy in range(4) for dx in range(7)]
    shown = on_the_map(hall)
    check('and the map shows all 29 marked or open', shown == 29, f'{shown} of 29')

    # dig deeper: one flight, repeated. Deep enough to leave the part of the
    # fixture that is already dug, so the repeat has to actually repeat.
    levels = 6
    code, text = dfk('dig', 'deeper', str(levels))
    check('dfk dig deeper runs for the agent',
          code == 0 and '(order accepted)' in text and 'cannot write' not in text,
          f'rc={code}: {" / ".join(text.strip().splitlines())[:160]}')
    marked, skipped = counted(text)
    check(f'the repeat reached exactly {levels} levels', marked + skipped == levels,
          f'{marked} marked + {skipped} already dug')
    stairs = [(ax, ay, az - 1 - i) for i in range(levels)]
    shown = on_the_map(stairs)
    check(f'and the map shows all {levels} stair tiles marked or open', shown == levels,
          f'{shown} of {levels}')
    # Designations only, not "open": the fixture may already be dug that deep,
    # and an open tile there says nothing about what this call marked.
    beyond = int(lua(f'local des = dfhack.maps.getTileFlags({ax}, {ay}, {az - 1 - levels}) '
                     'print((des and des.dig ~= df.tile_dig_designation.No) and 1 or 0)') or -1)
    check('and nothing was marked a level further than asked', beyond == 0,
          f'{beyond} designation(s) below the last flight')

    code, text = dfk('dig', 'deeper', '0')
    check('dfk dig deeper 0 is refused rather than digging nothing and saying so',
          code == 2 and 'usage' in text, f'rc={code}: {text.strip()[:80]}')

    inspect_and_dig(ax, ay, az)

    # build: every thing dfk offers has a shipped blueprint that builds that thing.
    source = Path('/app/dfkit/dfk').read_text()
    spec = dict(re.findall(r'^\s+(\w+)\)\s+echo "(\S+) \d+ \d+ \w+" ;;$', source, re.M))
    check('build_spec lists the ten things dfk build offers', len(spec) == 10, sorted(spec))
    for thing, symbol in sorted(spec.items()):
        blueprint = BLUEPRINTS / f'dfkit_build_{thing}.csv'
        lines = blueprint.read_text().splitlines() if blueprint.is_file() else []
        check(f'a blueprint ships for `dfk build {thing}` and builds a {symbol}',
              len(lines) >= 2 and lines[1].strip() == symbol, f'{blueprint.name}: {lines[:2]}')
    before = int(lua('print(#df.global.world.buildings.all)') or -1)
    for thing in sorted(spec):
        code, text = dfk('build', thing, f'{ax + 3},{ay + 6},{az}')
        check(f'dfk build {thing} runs for the agent',
              code == 0 and '(order accepted)' in text and 'cannot write' not in text,
              f'rc={code}: {" / ".join(text.strip().splitlines())[:160]}')
    after = int(lua('print(#df.global.world.buildings.all)') or -1)
    check('and at least one of them is a building the game now has', after > before,
          f'buildings {before} -> {after}')

    print(('\nFAILED: ' + ', '.join(fails)) if fails else '\nALL CHECKS PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
