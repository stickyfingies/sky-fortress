"""Tier 2: a fortress can be left and returned to inside one DF process.

This is the test EXECUTIVE-CORE.md 11.3 asks for, and it exists because a
premise nobody had walked shaped a whole design. `/opt/dfkit/LIFECYCLE.md`
records quit-to-title as "not possible" in 53.16, and section 2.1 built on it:
one game per container, switching means restarting DF, so the multi-fortress
lifecycle does not port. The "not possible" was true of the harness -- DF
ignores interface KEYS fed through dfhack-run in fortress mode -- and was never
true of the game. A person at the keyboard has always had the menu.

That distinction matters here more than at /opt, because here there IS a person
at the keyboard: the deployed container starts DF on the title screen and
nothing in the production path ever loads a fortress, so the player has been
choosing which one through DF's own menus since the day it shipped.

What this proves, in order:

  1. A REAL key press opens the fortress options menu. xdotool puts an event on
     the X server exactly as x11vnc does for a browser, so this is the player's
     path and not a simulated stand-in for it.
  2. That menu carries the control the whole design leans on.
  3. The real cursor can press it, and reaches DF's save panel.
  4. The save panel offers an in-place save, so leaving a fortress does not have
     to fork the save folder.
  5. Choosing it reaches the title screen WITH THE SAME PROCESS. The pid is
     asserted, because "no restart" is the entire claim -- a switch that kills
     DF needs park()'s deliberate-kill flag and a phase of its own, and a switch
     that does not needs neither.
  6. The fortress loads again from that title screen, still the same process.
  7. The harness's binding survives the round trip: `sitecheck` still says
     SITE-OK and the identity read back is the identity read before.

Needs a fixture. It fails loudly without one rather than skipping.
"""
import asyncio, json, os, re, subprocess, sys, tarfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, '/app')
import dfhack, saves

FIXTURE = os.environ.get('FIXTURE', '/fixture.tar.gz')
DFK = '/usr/local/bin/dfk'
DISPLAY = ':99'
# The control DF draws in fortress mode, and the one on the panel behind it.
# Literal, because that is what a version bump would move -- and moving it
# should fail here rather than in front of a player.
LEAVE = 'Save and return to title menu'
# DF's save panel offers up to three of these, and WHICH ones depends on the
# save: leaving a freshly restored fixture, only the two branching options are
# offered, and the fortress ends up in a NEW folder. Leave it a second time and
# the in-place save appears. Why the first is different is not established here
# -- what is established is that the folder forks once and then stops, which is
# the part the archive cares about. Measured, because the difference decides
# whether every switch grows the snapshot for ever.
IN_PLACE = 'Save to this timeline'
BRANCH = 'Save to new folder (same timeline)'
# The session id the forged pin carries. Distinctive on purpose: the refusal has
# to NAME the turn, and a check for a generic string would pass on a message
# that named nothing.
PIN_SESSION = '20260101T000000Z-switchtest'
fails = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  -- {detail}' if detail else ''), flush=True)
    if not ok:
        fails.append(name)


def dfk(*args, timeout=120):
    out = subprocess.run([DFK, *args], capture_output=True, text=True, timeout=timeout,
                         env={**os.environ, 'DISPLAY': DISPLAY})
    return re.sub(r'\x1b\[[0-9;]*m', '', out.stdout + out.stderr)


def lock_stub():
    """The screen lock, as a server that always says yes.

    `dfk gui pick` takes the lock before it touches the cursor, and refuses if
    it cannot -- correctly, and inconveniently for a test with no server. This
    is not the lock under test (tier 1 and test_integration.py own that); what
    is under test is what happens on DF's side of it.
    """
    class Handler(BaseHTTPRequestHandler):
        def _send(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send({'timeOwner': 'agent', 'phase': 'playing',
                        'screen': {'holder': None, 'reason': '', 'since': None}})

        def do_POST(self):
            self.rfile.read(int(self.headers.get('content-length') or 0))
            self._send({'ok': True})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 8080), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def press_escape():
    """A real X key event into DF's window -- the same thing x11vnc delivers."""
    window = subprocess.run(['xdotool', 'search', '--name', '^Dwarf Fortress$'],
                            capture_output=True, text=True,
                            env={**os.environ, 'DISPLAY': DISPLAY}).stdout.split()
    if not window:
        return False
    subprocess.run(['xdotool', 'key', '--window', window[0], 'Escape'],
                   env={**os.environ, 'DISPLAY': DISPLAY})
    return True


async def screen():
    """DF's rendered screen, as the agent reads it: focus plus numbered rows."""
    rows = {}
    focus = ''
    for line in dfhack.strip(await dfhack.run('dfkit/guipoke', 'screen')).splitlines():
        if line.startswith('FOCUS: '):
            focus = line[7:].strip()
        elif '|' in line[:3]:
            number, _, text = line.partition('|')
            if number.strip().isdigit():
                rows[int(number)] = text
    return focus, rows


async def find_label(label, tries=10):
    """Where a label is drawn, or None. Polled: DF renders a panel over several
    frames, and a single read can catch it half-drawn -- which it did, showing
    three of this panel's four options and no in-place save at all."""
    for _ in range(tries):
        _, rows = await screen()
        for y, text in rows.items():
            start = text.find(label)
            if start >= 0:
                return start + len(label) // 2, y
        await asyncio.sleep(1)
    return None


async def wait_focus(pattern, seconds=180):
    for _ in range(seconds):
        focus, _ = await screen()
        if re.search(pattern, focus):
            return focus
        await asyncio.sleep(1)
    return None


async def identity():
    """(id1, id2, site, name) from the loaded game, or None."""
    out = dfhack.strip(await dfhack.run('lua', '''
local u = reqscript('dfkit/util')
local s = u.site_identity()
if s then print(string.format('@@%d %d %d %s', s.id1, s.id2, s.site, s.name)) end
'''))
    match = re.search(r'@@(\d+) (\d+) (\d+) (.*)', out)
    return match.groups() if match else None


async def load(folder, world):
    for _ in range(80):
        state = dfhack.strip(await dfhack.run('dfkit/loadstep', folder, world))
        if 'LOADED' in state:
            return True
        if 'NOTFOUND' in state or 'NOCONTINUE' in state:
            print('  loadstep: ' + state.strip().splitlines()[-1], flush=True)
            return False
        await asyncio.sleep(3)
    return False


async def main():
    fixture = Path(FIXTURE)
    if not fixture.is_file():
        print(f'FATAL: no fixture at {fixture}. Mount one with -v <fort>.tar.gz:/fixture.tar.gz:ro',
              flush=True)
        return 2
    os.umask(0o002)
    lock_stub()

    save_root = saves.ROOT / saves.SAVE
    save_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fixture) as tar:
        tar.extractall(save_root, filter='data')
    folders = [p.name for p in save_root.iterdir() if p.is_dir()]
    check('the fixture unpacked into one save folder', len(folders) == 1, str(folders))
    if len(folders) != 1:
        return 1
    folder = folders[0]
    # The title screen lists WORLDS before saves, and two saves can share one --
    # which is exactly what a switch produces. Read the world from the save's own
    # DFHack sidecar rather than assuming the folder is unique.
    status = (save_root / folder / 'dfhack-status.dat')
    world = ''
    if status.is_file():
        line = next((l for l in status.read_text(errors='replace').splitlines()
                     if l.startswith('World name:')), '')
        world = line.removeprefix('World name:').strip().split(' (')[0]
    check('the save names its world', bool(world), world)

    subprocess.Popen(['Xvfb', DISPLAY, '-screen', '0', '1280x800x24', '-nolisten', 'tcp'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await asyncio.sleep(3)
    df = subprocess.Popen(['./dwarfort'], cwd=saves.ROOT,
                          env={**os.environ, 'DISPLAY': DISPLAY},
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await dfhack.wait_ready(timeout=180)

    check('a fortress loads from the title screen', await load(folder, world))
    before = await identity()
    check('the loaded game has an identity', before is not None, str(before))
    check('the harness bound itself to it',
          'SITE-OK' in dfhack.strip(await dfhack.run('dfkit/sitecheck')))
    # probe() is the ONE round trip the server makes, and since step 2 it is
    # also the only way the server can name the fortress. Check it against the
    # game's own answer rather than against itself.
    probed = (await dfhack.probe()).get('identity')
    check('probe names the fortress the game says is loaded',
          probed is not None and before is not None
          and (str(probed['id1']), str(probed['id2']), str(probed['site']), probed['name'])
              == tuple(before),
          f'{probed} vs {before}')

    # THE TURN'S PIN, written the way the server writes it when it claims the
    # fortress for a turn, and written BEFORE the switch rather than after it.
    #
    # This is the measurement step 5 exists for. Every other check on the
    # wrong-fortress gate forges a file: 7a below rewrites `site` and watches
    # the comparison refuse, which measures the comparison and nothing about
    # the world. The pin is different, because after step 4 the state directory
    # is KEYED by the loaded fortress -- bound and live agree by construction,
    # and a check that cannot fail is worth nothing (EXECUTIVE-CORE.md 11.6).
    # The pin names a fortress that does not move when the player moves, so
    # what follows measures the gate against a GENUINE state change: the same
    # save, the same process, the player's own key presses, and a fortress that
    # really has left.
    key = '-'.join(before[:3]) if before else '?'
    root = Path(os.environ.get('DFK_HARNESS') or f'{saves.ROOT}/harness')
    pin = root / '.pin'
    pin.write_text(f'key={key}\nsession={PIN_SESSION}\nstarted=now\n')
    check('a verb still acts on the fortress the turn is pinned to',
          'SITE-OK' in dfhack.strip(await dfhack.run('dfkit/sitecheck')))
    hovered = dfk('gui', 'hover', '1', '1')
    check('and a press into the pinned fortress is still allowed',
          'hovering cell' in hovered, hovered.strip().splitlines()[-1:] or ['(silence)'])

    # 1. THE PLAYER'S OWN KEY. Not simulateInput: DF ignores fed interface keys
    #    in fortress mode, which is the whole reason this was thought impossible.
    check('xdotool reached DF\'s window', press_escape())
    await asyncio.sleep(1)
    focus, _ = await screen()
    check('a real Escape opens the fortress options menu', focus.endswith('/Options'), focus)

    # 2 & 3. the control, and the real cursor pressing it
    at = await find_label(LEAVE)
    check(f'the options menu carries "{LEAVE}"', at is not None, str(at))
    if not at:
        return 1
    picked = dfk('gui', 'pick', str(at[0]), str(at[1]))
    check('the real cursor pressed it', 'clicked at' in picked,
          picked.strip().splitlines()[-1:] if picked else '')

    # 4. the save panel, and which saves it is willing to do.
    at = await find_label(IN_PLACE)
    in_place_first = at is not None
    if not at:
        at = await find_label(BRANCH, tries=3)
    check('the save panel offers a way to save', at is not None,
          f'in-place offered: {in_place_first}')
    if not at:
        return 1
    dfk('gui', 'pick', str(at[0]), str(at[1]))

    # 5. THE CLAIM: the title screen, in the same process.
    focus = await wait_focus(r'^title/')
    check('DF reaches the title screen', focus is not None, str(focus))
    check('DF did not restart to get there', df.poll() is None, f'pid {df.pid}')
    # THE PIN, against a fortress that really has gone. Nothing here is forged:
    # the pin was written while that fortress was loaded, and the player has
    # since left it by their own key presses.
    pinned = dfhack.strip(await dfhack.run('dfkit/sitecheck'))
    check('the gate refuses when the fortress a turn was pinned to has left',
          'SITE-OK' not in pinned and 'SITE-NOFORT' not in pinned
          and 'DFKIT-ERROR' in pinned, pinned.strip().splitlines()[-1:] or ['(silence)'])
    # WHICH turn, and WHICH fortress. "No fortress is loaded" is the answer this
    # would give without the pin, and it is true of the game and useless about
    # the turn -- it sends whoever reads it looking for a crash instead of for
    # the switch.
    check('the refusal names the turn and the fortress it began on',
          PIN_SESSION in pinned and key in pinned, pinned.strip()[-160:])
    stopped = dfhack.strip(await dfhack.run('dfkit/where'))
    check('a gated verb inside the turn stops rather than resolving a path',
          'this turn belongs to' in stopped,
          stopped.strip().splitlines()[-1:] or ['(silence)'])
    # And the interface exemption, which now has a condition. A press at the
    # title screen is normally allowed -- there is no map to change and no
    # fortpath to resolve. With a turn pinned it is not, because the controls
    # ON that screen load fortresses: a press here would be the harness
    # performing the switch, which is the one thing 11.4 says it must not do.
    blocked = dfk('gui', 'hover', '1', '1')
    check('a press at the title screen is refused while a turn is pinned',
          'hovering cell' not in blocked and 'this turn belongs to' in blocked,
          blocked.strip().splitlines()[-1:] or ['(silence)'])
    # `fort --retire` is on the gate's EXEMPTION list -- it must work on a
    # fortress that is not loaded, which is most of what it is for -- and the
    # first draft therefore went straight to the files when handed a key. That
    # made it the one verb that still acted here, in the one place the design
    # says nothing may act. Exempt from `require_site` is not the same as
    # ungated: it takes the weaker gate, and this is where that is measured.
    # Nothing else in the suite produces the pinned-away state.
    retired = root / 'forts' / key / 'retired'
    refused_retire = dfk('fort', '--retire', key, '--note', 'should not happen')
    check('retiring by key is refused too while the pinned fortress has gone',
          'this turn belongs to' in refused_retire and not retired.exists(),
          refused_retire.strip().splitlines()[-1:] or ['(silence)'])
    # The refusal has to be the gate's, not "no such fortress" -- a wrong
    # message here would send a reader after a missing directory.
    check('and it is refused for the pin, not for a missing fortress',
          'is filed under' not in refused_retire, refused_retire.strip()[-80:])

    pin.unlink()
    allowed = dfk('gui', 'hover', '1', '1')
    check('and with the pin gone the title-screen exemption is back',
          'hovering cell' in allowed, allowed.strip().splitlines()[-1:] or ['(silence)'])

    check('no fortress is loaded now',
          'SITE-NOFORT' in dfhack.strip(await dfhack.run('dfkit/sitecheck')))
    # The negative half of the check above, and the one the UI depends on: at
    # the title screen the server must say "no fortress", not keep flying the
    # last one's name over an empty game.
    blank = await dfhack.probe()
    check('probe reports no fortress at the title screen',
          blank.get('identity') is None and not blank['fort'], str(blank.get('identity')))
    # What a verb does in the window BETWEEN two fortresses, which is the window
    # every switch passes through. It matters to the design of the turn pin
    # (EXECUTIVE-CORE.md 11.5): if a gated verb refuses here, a turn cannot
    # survive a switch long enough to write into the wrong fortress's
    # directory, and the pin is a consistency guarantee rather than a barrier.
    idle = dfhack.strip(await dfhack.run('dfkit/where'))
    check('a gated verb refuses in the window between two fortresses',
          'no fortress is loaded' in idle, idle.strip().splitlines()[-1:] or ['(silence)'])
    # jobwatch is the one writer under fortpath() that no verb reaches directly
    # -- `dfk run` gates twice above it -- so its own gate has no way to fail
    # through the dispatcher. Drive the script itself to make the claim a
    # measurement instead of an assurance.
    watched = dfhack.strip(await dfhack.run('dfkit/jobwatch'))
    check('jobwatch refuses on its own with no fortress loaded',
          'no fortress is loaded' in watched,
          watched.strip().splitlines()[-1:] or ['(silence)'])

    # 6 & 7. back in, and still the same fortress to the harness.
    folders = sorted(p.name for p in save_root.iterdir() if p.is_dir() and p.name != 'current')
    print(f'  saves on disk after the switch: {folders}', flush=True)
    check('the fortress loads again from that title screen', await load(folder, world))
    check('still the same process, either side of the round trip', df.poll() is None,
          f'pid {df.pid}')
    after = await identity()
    check('the fortress that came back is the one that left', after == before,
          f'{before} -> {after}')
    check('the binding still matches the loaded game',
          'SITE-OK' in dfhack.strip(await dfhack.run('dfkit/sitecheck')))

    # 7a. THE MISMATCH BRANCH, which had never been run.
    #
    # check_site() has refused the wrong fortress since the day it was written
    # and nothing had ever seen it do it: every test either loads the bound
    # fortress or loads none, so the comparison always came out equal and a
    # branch that always passes is a branch nobody has checked
    # (EXECUTIVE-CORE.md 11.5 flags this as unmeasured).
    #
    # Be precise about what this measures. Forging `harness/site` measures the
    # COMPARISON -- that a bound identity which does not match the loaded one
    # stops the verbs and names both fortresses. It does NOT measure a genuinely
    # different fortress being loaded into a bound container; that still needs a
    # second save, and remains unmeasured.
    # Under the fortress's own directory now. The meaning shifts with it: this
    # is no longer "the harness is bound to a different fortress" but "the
    # directory KEYED by this identity records a different one", which is
    # corruption rather than a switch. It is still the only way to run
    # check_site()'s mismatch branch without a second save.
    site = root / 'forts' / key / 'site'
    kept = site.read_text() if site.is_file() else None
    check('the harness wrote down which fortress it is bound to', kept is not None,
          (kept or '').replace('\n', ' ').strip())
    site.write_text('id1=1\nid2=2\nsite=3\nname=Nowhere\nworld=Nowhere\n')
    wrong = dfhack.strip(await dfhack.run('dfkit/sitecheck'))
    check('a bound fortress that is not the loaded one is refused',
          'SITE-OK' not in wrong and 'wrong fortress loaded' in wrong,
          wrong.strip().splitlines()[-1:] or ['(silence)'])
    check('the refusal names both fortresses, not just the fact of a mismatch',
          'Nowhere' in wrong and (before or ('',))[-1] in wrong, wrong.strip()[-140:])
    # And the interface gate, which is the weaker of the two: a press is allowed
    # with no fortress loaded, but NOT into the wrong one. This is the half of
    # require_site_or_none that the title-screen sweep cannot reach.
    pressed = dfk('gui', 'pick', '1', '1')
    check('a gui press refuses the WRONG fortress even though it allows none',
          'wrong fortress loaded' in pressed and 'clicked at' not in pressed,
          pressed.strip().splitlines()[-1:] or ['(silence)'])
    if kept is not None:
        site.write_text(kept)
    check('putting the binding back restores SITE-OK',
          'SITE-OK' in dfhack.strip(await dfhack.run('dfkit/sitecheck')))

    # 8. DOES EVERY SWITCH FORK THE SAVE FOLDER?
    #
    # It matters for the archive, not for the game: saves.SAVE_DIRS carries the
    # whole save tree, so a folder per switch is a snapshot that grows every
    # time the player changes their mind. Look at the panel a second time and
    # back out without saving, so this costs a menu and not another copy of the
    # fortress.
    press_escape()
    await asyncio.sleep(1)
    at = await find_label(LEAVE, tries=5)
    if at:
        dfk('gui', 'pick', str(at[0]), str(at[1]))
        again = await find_label(IN_PLACE, tries=6)
        check('the second switch is offered an in-place save, so the save '
              'folder forks once and then stops', again is not None,
              f'first switch in-place: {in_place_first}; second: {again is not None}')
    else:
        check('the options menu opened for a second look', False, 'no LEAVE control found')
    for _ in range(3):
        press_escape()
        await asyncio.sleep(0.6)
    focus, _ = await screen()
    check('backed out without saving again', focus.endswith('/Default'), focus)

    print(('SWITCH FAILED: ' + ', '.join(fails)) if fails else 'SWITCH PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
