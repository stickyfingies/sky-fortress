"""End-to-end: real DF + DFHack + server.py, against a stub R2.

Runs inside the image, against a real DF process. Covers everything reachable
without a fortress -- notably that a save which cannot be confirmed leaves DF
running instead of killing it. See README for the docker command; a DF or
DFHack version bump should be treated as suspect until this passes.
"""
import asyncio, json, sys
from pathlib import Path
import aiohttp

BASE = 'http://127.0.0.1:8080'
fails = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  -- {detail}' if detail else ''), flush=True)
    if not ok:
        fails.append(name)


async def status(session):
    async with session.get(BASE + '/api/status') as r:
        return await r.json()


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

        # 10. the turn endpoint, over real HTTP, with a stub in place of the
        #     agent. PLAY_BIN=/bin/echo makes a "turn" that prints its
        #     instruction and exits 0 -- enough to prove the whole path without
        #     a model, a key, or a single token of anyone's credit.
        async with session.post(BASE + '/api/turn', json={'instruction': '  '}) as r:
            check('POST /api/turn refuses an empty instruction', r.status == 400, f'HTTP {r.status}')
        async with session.post(BASE + '/api/turn', json={'instruction': 'dig us a dining hall'}) as r:
            body = await r.json() if r.status == 202 else await r.text()
            check('POST /api/turn accepts the turn', r.status == 202, f'HTTP {r.status}: {str(body)[:200]}')
            session_id = body['session'] if r.status == 202 else None
        state = await status(session)
        check('a turn in flight is not safeToStop', state['safeToStop'] is False, json.dumps(state))

        record = {}
        for _ in range(60):
            async with session.get(BASE + '/api/turns') as r:
                records = (await r.json())['turns']
            record = next((t for t in records if t['session'] == session_id), {})
            if record.get('exit') is not None:
                break
            await asyncio.sleep(0.5)
        check('the turn finishes and is recorded', record.get('exit') == 0, json.dumps(record)[:300])
        check('the record keeps what the turn printed',
              'dig us a dining hall' in (record.get('report') or ''), json.dumps(record)[:300])
        # No fortress is loaded, so the save cannot happen -- and must not take
        # the turn down with it. The turn ran; the checkpoint did not.
        check('a save that cannot happen does not fail the turn',
              str(record.get('save', '')).startswith('failed'), str(record.get('save')))
        async with session.get(BASE + f'/api/turns/{session_id}/log') as r:
            log = await r.text()
        check('the log carries the exit marker', '=== exit 0 ===' in log, log[-120:])
        check('the fortress is released when the turn ends',
              (await status(session))['turns'] == 0)
        async with session.get(BASE + '/api/turns/../../etc/passwd/log') as r:
            check('a turn log cannot be asked for by path', r.status in (400, 404), f'HTTP {r.status}')

    print(f'\n{"FAILED: " + ", ".join(fails) if fails else "ALL CHECKS PASSED"}')
    return 1 if fails else 0


sys.exit(asyncio.run(main()))
