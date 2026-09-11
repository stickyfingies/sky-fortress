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
import os, pwd, re, subprocess, sys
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
    """quickfort's tally, as explain_dig words it: marked now + skipped because
    already dug. Together they are every tile the blueprint reached."""
    marked = sum(int(n) for n in re.findall(r'(\d+) new tile\(s\) marked', text))
    skipped = sum(int(n) for n in re.findall(r'(\d+) tile\(s\) were skipped', text))
    return marked, skipped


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

    # dig home: one stair on the surface, then a 7x4 hall on the level below.
    code, text = dfk('dig', 'home')
    check('dfk dig home runs for the agent',
          code == 0 and '(order accepted)' in text and 'cannot write' not in text,
          f'rc={code}: {" / ".join(text.strip().splitlines())[:160]}')
    # Not "== 29": the fixture's entrance stair already exists, and quickfort
    # passes over a tile that is already what it asks for without counting it
    # either way -- observed as 28 marked + 0 skipped, with the map showing all
    # 29. The tally proves quickfort acted and stayed inside the blueprint; the
    # map check below is the one that proves every tile.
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
