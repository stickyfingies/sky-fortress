"""End-to-end: real DF + DFHack + server.py, against a stub R2.

Runs inside the image, against a real DF process. Covers everything reachable
without a fortress -- notably that a save which cannot be confirmed leaves DF
running instead of killing it. See README for the docker command; a DF or
DFHack version bump should be treated as suspect until this passes.
"""
import asyncio, json, os, re, struct, sys
from pathlib import Path
import aiohttp
import contextlib

sys.path.insert(0, '/app')
import dfhack

BASE = 'http://127.0.0.1:8080'
fails = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  -- {detail}' if detail else ''), flush=True)
    if not ok:
        fails.append(name)


async def focus():
    """What screen DF itself thinks is on top. The witness for every press."""
    return dfhack.strip(await dfhack.run('dfkit/guipoke', 'focus')).strip()


async def dfk(*args, server=None):
    """A verb, run as the agent runs it.

    NOT `subprocess.run`: that blocks this file's event loop, and the RFB client
    these checks depend on gets dropped by x11vnc the moment nobody is draining
    its socket. The same mistake cost tier 2 three checks that passed while
    proving nothing.
    """
    environment = dict(os.environ)
    if server:
        environment['DFK_SERVER'] = server
    process = await asyncio.create_subprocess_exec(
        '/usr/local/bin/dfk', *args, env=environment,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    return process, asyncio.create_task(process.communicate())


async def dfk_done(pair):
    process, task = pair
    out, _ = await task
    return process.returncode, dfhack.strip(out.decode('utf-8', 'replace'))

async def status(session):
    async with session.get(BASE + '/api/status') as r:
        return await r.json()


async def rfb_client(session):
    """A real VNC client over the page's own WebSocket, handshake and all.

    The screen lock is not a flag to be asserted -- it is a claim that a
    connected client's input stops reaching the game. So this speaks RFB
    through /websockify, exactly as the browser does, and the check that
    follows asks DF where its mouse is.
    """
    ws = await session.ws_connect(BASE + '/websockify', protocols=('binary',))
    buffer = bytearray()

    async def read(count):
        while len(buffer) < count:
            message = await asyncio.wait_for(ws.receive(), timeout=15)
            if message.type is not aiohttp.WSMsgType.BINARY:
                raise RuntimeError(f'screen socket closed: {message.type}')
            buffer.extend(message.data)
        out = bytes(buffer[:count])
        del buffer[:count]
        return out

    await read(12)                       # server version
    await ws.send_bytes(b'RFB 003.008\n')
    count = (await read(1))[0]
    await read(count)                    # security types
    await ws.send_bytes(bytes([1]))      # None
    await read(4)                        # security result
    await ws.send_bytes(bytes([1]))      # shared
    head = await read(24)
    await read(int.from_bytes(head[20:24], 'big'))
    width, height = int.from_bytes(head[:2], 'big'), int.from_bytes(head[2:4], 'big')
    return ws, read, width, height


async def mouse_at():
    """Where the GAME thinks the pointer is. The instrument that cannot lie
    about the lock, because it is on the far side of it."""
    output = await dfhack.run('lua', 'print("@@" .. df.global.gps.mouse_x .. "," .. df.global.gps.mouse_y)')
    found = re.search(r'@@(-?\d+,-?\d+)', dfhack.strip(output))
    return found.group(1) if found else 'unreadable'


async def point_at(ws, x, y):
    await ws.send_bytes(struct.pack('>BBHH', 5, 0, x, y))
    await asyncio.sleep(1.5)


async def main():
    async with aiohttp.ClientSession() as session:
        # 1. server comes up and restores (empty bucket -> ready)
        for _ in range(120):
            try:
                state = await status(session)
                if state['phase'] != 'restoring':
                    break
            except aiohttp.ClientError:
                pass
            await asyncio.sleep(0.5)
        check('server reaches ready from an empty bucket', state['phase'] == 'ready', json.dumps(state))
        check('ready is safeToStop (idle container can sleep)', state['safeToStop'] is True)
        check('ready is not holdingUnsavedWork', state['holdingUnsavedWork'] is False)

        # 2. start DF -- this also exercises focus_game() finding the X window,
        #    which DFHack could plausibly have renamed.
        async with session.post(BASE + '/api/start') as r:
            check('POST /api/start succeeds with DFHack loaded', r.status == 200, f'HTTP {r.status}: {(await r.text())[:200]}')
        state = await status(session)
        check('phase is playing', state['phase'] == 'playing', json.dumps(state))
        check('playing is not safeToStop', state['safeToStop'] is False)

        # 3. DFHack is actually reachable in the running game
        sys.path.insert(0, '/app')
        import dfhack, saves
        probe = await dfhack.wait_ready()
        check('dfhack reachable in the running game', 'paused' in probe and 'stage' in probe, json.dumps(probe))
        check('probe reports no fortress at the main menu', probe['map'] is False and probe['fort'] is False)

        # 3a. THE GATE. DF is running with no fortress, which is the state in
        #     which every world-changing verb must refuse -- and, as of the
        #     dispatcher gate, refuse by DEFAULT rather than because someone
        #     remembered. The verb list is read out of `dfk` itself for the same
        #     reason check-verbs.mjs exists: a list typed here would drift.
        #     The ALLOWED set is hardcoded, on purpose and in the other
        #     direction -- widening `dfk`'s allowlist without saying so here
        #     fails this check, which is exactly when someone should be asked.
        #     `forts` joined it with step 6 and `fort` did NOT, which is the
        #     distinction worth keeping: listing the fortresses this container
        #     holds files for is most useful when none is loaded, while `fort`
        #     means "this one" and has nothing to answer without one. So `fort`
        #     stays in the sweep below and must refuse like the rest.
        #     `doc` and `wiki` joined it for a different reason again: they
        #     change nothing and read nothing out of the game. They are the two
        #     documentations shipped in the image -- DFHack's own manual and the
        #     cached game wiki -- and an agent that cannot look a tool up until
        #     a fortress is loaded is worst off exactly when it is most lost.
        ALLOWED = {'help', '--help', '-h', 'screen', 'gui', 'raw', 'forts', 'doc', 'wiki'}
        # The arguments that made three of these dangerous. `dfk build` and
        # `dfk apply` skipped their gated position lookup when handed explicit
        # coordinates and went straight to quickfort; bare, they would refuse
        # for want of an argument and prove nothing.
        ARGS = {'apply': ('library/dreamfort.csv', '10,10,10'),
                'undo': ('library/dreamfort.csv', '10,10,10'),
                'build': ('depot', '10,10,10')}
        dispatch = Path('/app/dfkit/dfk').read_text()
        dispatch = dispatch[dispatch.index('DFK_LINE='):]
        verbs = sorted({one for label in re.findall(r'^ {4}([a-z|_-]+)\)', dispatch, re.M)
                        for one in label.split('|')} - ALLOWED)
        check('the sweep found the verbs to sweep', len(verbs) > 10, f'{len(verbs)}: {verbs}')
        leaked = []
        for verb in verbs:
            code, out = await dfk_done(await dfk(verb, *ARGS.get(verb, ()), server=BASE))
            if code == 0 or 'no fortress is loaded' not in out:
                leaked.append(f'{verb} -> rc={code}: {out.strip().splitlines()[-1:]}')
        check('every world-changing verb refuses with no fortress loaded',
              not leaked, '; '.join(leaked) or f'{len(verbs)} verbs refused')

        # The other half: the allowlist has to still WORK here, or the gate has
        # simply broken the agent's only way to find out where it is.
        code, out = await dfk_done(await dfk('help'))
        check('help still answers with no fortress', code == 0 and 'dfk status' in out, out[:80])
        code, out = await dfk_done(await dfk('gui', 'screen'))
        check('the agent can still SEE the title screen', code == 0 and 'title' in out.lower(),
              out.strip().splitlines()[:1])
        code, out = await dfk_done(await dfk('screen', 'status', server=BASE))
        check('the screen lock still answers with no fortress',
              code == 0 and 'SCREEN:' in out, out.strip()[:60])
        # The other half of step 6's exemption. This container has no fortress
        # directories at all, so what is measured is that the verb answers and
        # says so, rather than refusing for want of a game -- an empty list and
        # a refusal are different answers and only one of them is true here.
        code, out = await dfk_done(await dfk('forts'))
        check('forts answers with no fortress, since that is what it is for',
              code == 0 and 'no fortress is loaded' not in out, f'rc={code}: {out.strip()[:80]}')
        # The documentation pair. Their whole value is being readable before
        # anything is loaded, so "exempt" has to mean they ANSWER here, not
        # merely that the sweep skips them. `doc` is also asked about a tool
        # this build does not have, because saying so is the thing it is for.
        code, out = await dfk_done(await dfk('doc', 'autofarm'))
        check('dfk doc answers with no fortress loaded',
              code == 0 and 'IN THIS BUILD' in out, f'rc={code}: {out.strip()[:80]}')
        code, out = await dfk_done(await dfk('doc', 'labormanager'))
        check('and still says which documented tools this build does not have',
              code == 0 and 'NOT IN THIS BUILD' in out, f'rc={code}: {out.strip()[:80]}')
        code, out = await dfk_done(await dfk('wiki', 'Farming'))
        check('dfk wiki answers with no fortress loaded',
              code == 0 and 'farm plot' in out.lower(), f'rc={code}: {out.strip()[:80]}')
        # ...and the writers inside the allowlisted verb are gated too, but on
        # the WEAKER predicate -- which at the title screen means they are
        # ALLOWED. A press with no fortress loaded has no fortress to press
        # into: no fortpath() in its path and no map to change, so the hazard
        # the gate exists for is absent by construction, and refusing here
        # would only make the title screen undrivable. It still has to take the
        # screen lock, which the four checks in the x11vnc section below
        # measure mid-press. The refusal this predicate DOES give -- a fortress
        # loaded that is not the bound one -- is measured in test_switch.py
        # against a forged harness/site, there being no second fortress here.
        # This check is worth keeping in the tightening direction: re-gate the
        # presses on require_site and it fails, which is when to ask a human.
        code, out = await dfk_done(await dfk('gui', 'pick', '1', '1', server=BASE))
        check('a gui press is not refused for want of a fortress',
              code == 0 and 'no fortress is loaded' not in out, f'rc={code}: {out.strip()[:120]}')

        # 3b. Where DF ACTUALLY saves. Asserting this against a running DF is
        #     the only check that catches a wrong save path -- the unit tests
        #     cannot, because they build their fixtures from the same constant.
        #     DF creates its data directory on first launch, so it exists by now.
        df_save = saves.ROOT / saves.SAVE
        check('DF created the directory we back up', df_save.is_dir(), str(df_save))
        stray = saves.ROOT / 'save'
        check('nothing is hiding in the old install-dir save path',
              not (stray.is_dir() and any(stray.rglob('*'))), str(stray))
        # Every path DF creates must be inside something we archive, or be a
        # parent of one. A new DF version adding a sibling directory fails here.
        covered = [saves.ROOT / d for d in saves.SAVE_DIRS]
        created = list((saves.ROOT / saves.USER_DATA).rglob('*'))
        missed = [p for p in created
                  if not any(p == c or c in p.parents or p in c.parents for c in covered)]
        check('every path DF creates under userdata is backed up', not missed,
              f'{len(created)} paths, uncovered: {[str(p) for p in missed]}')
        check('an empty save is refused, not published as a backup',
              saves.has_save_data() is False)

        # 4. saving with no fortress must fail cleanly, not hang or half-succeed
        async with session.post(BASE + '/api/save') as r:
            body = await r.text()
            check('POST /api/save refuses cleanly with no fortress', r.status == 409 and 'nothing to save' in body, f'HTTP {r.status}: {body[:200]}')
        state = await status(session)
        check('failed save leaves phase playing', state['phase'] == 'playing', json.dumps(state))

        # 5. viewer counting drives the park timer
        check('no viewers before connecting', state['viewers'] == 0)
        ws1 = await session.ws_connect(BASE + '/websockify', protocols=('binary',))
        await asyncio.sleep(0.5)
        check('one viewer after connecting', (await status(session))['viewers'] == 1)
        ws2 = await session.ws_connect(BASE + '/websockify', protocols=('binary',))
        await asyncio.sleep(0.5)
        check('two viewers share one game', (await status(session))['viewers'] == 2)
        await ws2.close()
        await asyncio.sleep(0.5)
        check('closing one tab leaves the other counted', (await status(session))['viewers'] == 1)

        # 5b. THE SCREEN LOCK. The one thing that has to be true is that a
        #     player connected right now cannot touch the game while the agent
        #     holds it -- so this drives a real RFB client and asks DF.
        viewer, read, width, height = await rfb_client(session)
        await asyncio.sleep(0.5)

        async def moves(x, y):
            before = await mouse_at()
            await point_at(viewer, x, y)
            return before, await mouse_at()

        before, after = await moves(240, 240)
        check('a connected client can move the pointer before the lock',
              before != after, f'{before} -> {after}')
        check('nothing holds the screen to begin with',
              (await status(session))['screen']['holder'] is None)

        async with session.post(BASE + '/api/screen/take',
                                json={'reason': 'opening the trade screen'}) as r:
            body = await r.json() if r.status == 200 else await r.text()
            check('POST /api/screen/take succeeds', r.status == 200, f'HTTP {r.status}: {str(body)[:200]}')
        state = await status(session)
        check('status says who holds the screen and why',
              state['screen']['holder'] == 'agent'
              and state['screen']['reason'] == 'opening the trade screen', json.dumps(state['screen']))

        before, after = await moves(560, 480)
        check('THE LOCK HOLDS: the same live client cannot move the pointer',
              before == after, f'{before} -> {after}')

        # And the player is not left staring at a dead rectangle: a full
        # framebuffer request must still be answered while the lock is on.
        await viewer.send_bytes(struct.pack('>BBHHHH', 3, 0, 0, 0, width, height))
        picture = 0
        with contextlib.suppress(asyncio.TimeoutError, RuntimeError):
            while picture < width * height:
                picture += len(await read(1 << 16))
        check('the picture keeps flowing while the screen is locked',
              picture >= width * height, f'{picture} bytes')

        async with session.post(BASE + '/api/screen/take', json={'reason': 'a second turn'}) as r:
            check('a second take is refused rather than silently granted', r.status == 409, f'HTTP {r.status}')

        async with session.post(BASE + '/api/screen/drop') as r:
            check('POST /api/screen/drop succeeds', r.status == 200, f'HTTP {r.status}')
        check('nothing holds the screen afterwards',
              (await status(session))['screen']['holder'] is None)
        before, after = await moves(880, 600)
        check('THE LOCK LIFTS: the same live client has its input back',
              before != after, f'{before} -> {after}')
        async with session.post(BASE + '/api/screen/drop') as r:
            body = await r.json()
            check('dropping a lock nobody holds is not an error',
                  r.status == 200 and body['released'] is False, f'HTTP {r.status}: {body}')

        # 5c. THE SCREEN PATH. Step 10 proved the player's hands can be taken
        #     off the game. What it left open -- and what gated `dfk gui` and
        #     `dfk trade` for two steps -- is whether anything can PRESS a
        #     control once they are. So this runs the real verb, with that same
        #     live client still connected, and asks DF what its own focus is.
        #
        #     No fortress here, so the screen under test is the title screen.
        #     That is enough: the two press mechanisms are the same ones a menu
        #     needs, and the one that matters -- `xdotool` aiming a real pointer
        #     while x11vnc holds the client out -- has nothing to do with
        #     whether a map is loaded.
        started = await focus()
        check('the title screen is where this starts', started == 'title/Default', started)

        # This is weaker than it looks and is named for what it proves: a read
        # that took the lock and dropped it again would pass. Reads are far too
        # fast to poll mid-verb the way the press below is, so that a read takes
        # NOTHING rests on `cmd_gui` dispatching buttons/screen/focus straight
        # to `run_lua` with no `with_screen` in the path.
        code, text = await dfk_done(await dfk('gui', 'focus'))
        check('a screen READ answers and leaves nothing held',
              code == 0 and (await status(session))['screen']['holder'] is None,
              f'rc={code}: {text.strip()[:80]}')

        # The lock has to be held DURING the press, not merely taken and dropped
        # around it. Polling while the verb runs is the only way to see that,
        # and it is why `dfk` above is a subprocess this loop can watch.
        pressing = await dfk('gui', 'click', 'Settings')
        held = None
        for _ in range(80):
            if pressing[1].done():
                break
            spotted = (await status(session))['screen']
            if spotted['holder']:
                held = spotted
                break
            await asyncio.sleep(0.2)
        code, text = await dfk_done(pressing)
        check('the screen is locked WHILE the verb presses, with a reason',
              bool(held) and held['holder'] == 'agent' and held['reason'],
              json.dumps(held))
        pressed = await focus()
        check('THE PRESS LANDS: a control was activated under x11vnc',
              code == 0 and pressed == 'title/Settings', f'rc={code} focus={pressed}: {text.strip()[:120]}')
        check('and the lock comes off by itself',
              (await status(session))['screen']['holder'] is None)
        before, after = await moves(300, 300)
        check('the player has their pointer back afterwards', before != after, f'{before} -> {after}')

        # Screen verbs CHAIN: the second one starts from the sheet the first
        # opened. A version of this reset to the top level on every take, which
        # made `dfk trade open` followed by anything else impossible.
        code, text = await dfk_done(await dfk('gui', 'click', 'Done'))
        check('a second verb starts from the screen the first one left',
              code == 0 and await focus() == 'title/Default', f'rc={code}: {text.strip()[:120]}')

        # FAIL CLOSED. If the lock cannot be taken, nothing may be pressed --
        # and it must not read afterwards like it was attempted.
        code, text = await dfk_done(await dfk('gui', 'click', 'Settings',
                                              server='http://127.0.0.1:9'))
        check('with no lock to take, a press REFUSES',
              code == 3 and 'did NOT happen' in text, f'rc={code}: {text.strip()[:120]}')
        check('and it really did not press anything', await focus() == 'title/Default')

        check('a viewer is who the clock belongs to',
              (await status(session))['timeOwner'] == 'player')
        await viewer.close()
        await asyncio.sleep(0.5)

        # 6. reconnecting cancels a pending park
        await ws1.close()
        await asyncio.sleep(0.5)
        ws2 = await session.ws_connect(BASE + '/websockify', protocols=('binary',))
        await asyncio.sleep(4)  # longer than PARK_GRACE; the reconnect must win
        state = await status(session)
        check('reconnecting cancels the pending park',
              state['viewers'] == 1 and state['phase'] == 'playing', json.dumps(state))

        # 7. FAIL-SAFE: if the save cannot even be attempted, DF must be left
        #    ALIVE. Break dfhack-run to force the failure for real.
        #    The break is a flag file the harness's dfhack-run shim watches, not
        #    a chmod of the real binary: root owns the install tree now, and the
        #    server is a separate process, so neither a chmod nor a reference
        #    swap from here would reach it. See scripts/local-container.py.
        broken = Path('/tmp/dfhack-run.broken')
        broken.touch()
        try:
            await ws2.close()
            await asyncio.sleep(8)
            state = await status(session)
            check('unconfirmable save leaves DF running', state['phase'] == 'playing', json.dumps(state))
            check('park says why it did not shut down',
                  'Unattended save failed' in (state['error'] or ''), repr(state['error']))
            check('an unconfirmed save is never safeToStop', state['safeToStop'] is False)
        finally:
            broken.unlink(missing_ok=True)
        check('DF survived the failed park', (await dfhack.probe())['map'] is False)

        # 8. no fortress loaded -> nothing to lose, so park instead of billing
        #    for an idle title screen forever.
        ws3 = await session.ws_connect(BASE + '/websockify', protocols=('binary',))
        await asyncio.sleep(0.5)
        await ws3.close()
        await asyncio.sleep(10)
        state = await status(session)
        check('title screen with no fortress parks itself', state['phase'] == 'parked', json.dumps(state))
        check('parked is safeToStop (container can finally sleep)', state['safeToStop'] is True)
        check('parked is not holdingUnsavedWork', state['holdingUnsavedWork'] is False)

        # 9. a parked game can be started again
        async with session.post(BASE + '/api/start') as r:
            check('parked game restarts', r.status == 200, f'HTTP {r.status}: {(await r.text())[:200]}')

        # 10. the turn endpoint, at the title screen -- which is the only state
        #     this file has, on purpose: tier 2's first check is the one that
        #     must still run after a DF version bump with no fixture to hand.
        #
        #     A turn needs a fortress now. run_turn files its record under one
        #     and hands `play` that key, so with none loaded the honest answer
        #     is a refusal -- and the refusal has to say NO FORTRESS rather than
        #     blaming DFHack, or whoever reads it goes looking for a broken
        #     bridge. The end-to-end round trip (202 -> record -> log) lives in
        #     test_turns.py now, where a stubbed identity can supply a key. It
        #     never ran against a loaded fortress here either -- PLAY_BIN is
        #     /bin/echo -- so what moved is the transport, and the transport is
        #     driven there through aiohttp's own client against the same routes.
        #
        #     DF has just been restarted by check 9, so wait for DFHack before
        #     asking: without this the refusal can come out of the could-not-ask
        #     branch, which is a different sentence and a different bug.
        await dfhack.wait_ready()
        async with session.post(BASE + '/api/turn', json={'instruction': '  '}) as r:
            check('POST /api/turn refuses an empty instruction', r.status == 400, f'HTTP {r.status}')
        before = (await status(session))['turns']
        async with session.post(BASE + '/api/turn', json={'instruction': 'dig us a dining hall'}) as r:
            body = await r.text()
            check('POST /api/turn REFUSES a turn with no fortress loaded',
                  r.status == 409 and 'No fortress is loaded' in body,
                  f'HTTP {r.status}: {body[:200]}')
        state = await status(session)
        check('the refused turn claimed nothing', state['turns'] == before,
              f'{before} -> {state["turns"]}')
        forts = sorted(entry.name for entry in Path('/opt/df/harness/forts').glob('*'))
        check('and it created no fortress directory to file itself under',
              not forts, str(forts))
        async with session.get(BASE + '/api/turns') as r:
            listed = await r.json()
        check('the turn list says WHY it is empty rather than just being empty',
              listed['turns'] == [] and 'No fortress is loaded' in listed.get('reason', ''),
              json.dumps(listed)[:200])
        # The path-traversal check that used to sit here is gone rather than
        # moved-and-kept. It could not fail twice over: with no fortress every
        # session id 404s before the name is looked at, and an HTTP client
        # resolves `..` out of the path before it is sent, so what reached the
        # router was `/etc/passwd/log` -- a 404 for want of a ROUTE, with the
        # session regex it was written to test never reached. It is now put to
        # the handler directly, with a fortress, in test_turns.py.

    print(f'\n{"FAILED: " + ", ".join(fails) if fails else "ALL CHECKS PASSED"}')
    return 1 if fails else 0


sys.exit(asyncio.run(main()))
