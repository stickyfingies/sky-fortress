"""Tier 2: the round trip that proves harness state survives a restart.

Everything else in this repo's test suite runs against DF with no fortress
loaded, because DF has no headless worldgen or embark. That is enough for the
save paths it was written for and useless for the executive core, where every
verb needs a loaded map. This test closes that gap by RESTORING a fixture
fortress rather than generating one.

What it proves, in order:

  1. A save on disk can be loaded unattended -- loadstep clicks the title screen.
  2. The verbs answer from the live fort, and `dfk where` persists an anchor.
  3. Time passes and the fortress survives it -- `dfk run` moves the clock, and
     says so with the range the clock actually shows.
  4. `dfk run` never reports time that did not pass, proved by stubbing the
     unpause out from under it. A verb that cannot fail is not a check.
  5. Refusals refuse: `dfk cancel` on a bad id, and with no argument at all,
     exit non-zero rather than printing usage and reporting success.
  6. quicksave works WITH A FORTRESS LOADED. The README records this path as
     covered only up to "no fortress loaded"; this is the play-test it asks for.
  7. A backup carries the harness directory, and a restore brings the anchor
     back with the same value. Without that, every container restart silently
     forgets where the fortress entrance is (EXECUTIVE-CORE.md 2.2).

Needs a fixture: FIXTURE=/path/to/save.tar.gz inside the container, holding one
save folder. It fails loudly without one rather than skipping -- a test that
quietly does nothing is the failure this project exists to avoid.
"""
import asyncio, grp, json, os, re, shutil, stat as statmod, subprocess, sys, tarfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from aiohttp import web

sys.path.insert(0, '/app')
import dfhack, saves

FIXTURE = os.environ.get('FIXTURE', '/fixture.tar.gz')
DFK = '/usr/local/bin/dfk'
fails = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  -- {detail}' if detail else ''), flush=True)
    if not ok:
        fails.append(name)


def dfk(*args):
    """A verb, with DF's colour codes and CP437 noise stripped off."""
    return dfk_full(*args)[1]


def dfk_full(*args, server=None, timeout=120):
    environment = {**os.environ, 'DFK_SERVER': server} if server else None
    out = subprocess.run([DFK, *args], capture_output=True, text=True,
                         timeout=timeout, env=environment)
    return out.returncode, re.sub(r'\x1b\[[0-9;]*m', '', out.stdout + out.stderr)


def clock_owner_stub(owner):
    """A stand-in for the server, saying only who owns the clock.

    The real answer comes from server.py counting viewers, which tier 1 checks
    against a real WebSocket. What is checked HERE is the half tier 1 has no
    fortress for: that `dfk run` behaves differently depending on the answer,
    against a live fort where the difference is visible in pause_state.

    In a THREAD, and not on this file's event loop, which is the whole reason
    the first version of this test passed while proving nothing. Every verb here
    is a blocking `subprocess.run`, so an aiohttp stub sharing the loop cannot
    answer while `dfk` is the thing asking: the request timed out, `dfk` fell
    back to "nobody is watching", and three checks written to catch the co-play
    regime quietly exercised the solo one instead.
    """
    state = {'timeOwner': owner, 'timeRequest': None, 'refusePosts': False}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(state).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            size = int(self.headers.get('Content-Length', '0'))
            body = json.loads(self.rfile.read(size) or b'{}')
            if self.path == '/api/time/request':
                if state['refusePosts']:
                    self.send_error(500)
                    return
                state['timeRequest'] = body
                answer = body
            elif self.path == '/api/time/drop':
                if state['timeRequest'] and state['timeRequest'].get('id') == body.get('id'):
                    state['timeRequest'] = None
                answer = {'released': state['timeRequest'] is None}
            else:
                self.send_error(404)
                return
            encoded = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 8099), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return state, server


def stub_r2():
    """The private R2 bridge, as a local directory. Same shape as
    scripts/local-container.py; inlined so this test runs on its own.

    IN A THREAD, WITH ITS OWN LOOP, and for the second time in this file for
    the same reason -- see clock_owner_stub, which records it first. Every verb
    here is a blocking `subprocess.run`, so a server sharing this file's event
    loop cannot answer while `dfk` is the thing asking. `dfk report` PUTs its
    harness issue to this bridge; on the loop it waited out the whole timeout
    and the check written to prove reports are filed failed with a urllib
    traceback. Measured in the image: 8.1s to a TimeoutError on the loop,
    0.1s and a 204 off it.

    So: not `await stub_r2()`. The loop this test awaits on is the loop that
    has to be free while a verb runs.
    """
    root = Path('/tmp/test-r2-fortress')

    async def handler(request):
        path = (root / request.path.lstrip('/')).resolve()
        if not path.is_relative_to(root):
            raise web.HTTPForbidden()
        if request.method == 'PUT':
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(await request.read())
            return web.Response(status=204)
        if not path.exists():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    ready = threading.Event()

    def serve():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_route('*', '/{path:.*}', handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, '127.0.0.1', 8090).start())
        ready.set()
        loop.run_forever()

    threading.Thread(target=serve, daemon=True).start()
    # A stub that never came up would fail every check that depends on it with
    # a connection error, which reads like a bug in the thing being tested.
    if not ready.wait(20):
        raise RuntimeError('the stub R2 bridge never came up on 127.0.0.1:8090')


async def load_fortress(folder):
    """Click through the title screen. One frame per call, so this is a loop and
    not a call -- see loadstep.lua."""
    for _ in range(60):
        out = await dfhack.run('dfkit/loadstep', folder)
        state = dfhack.strip(out)
        if 'LOADED' in state:
            return True
        if 'NOTFOUND' in state or 'NOCONTINUE' in state:
            return False
        await asyncio.sleep(3)
    return False


async def main():
    fixture = Path(FIXTURE)
    if not fixture.is_file():
        print(f'FATAL: no fixture at {fixture}. Mount one:\n'
              f'  docker run -v /opt/fixtures/<fort>.tar.gz:/fixture.tar.gz:ro ...',
              flush=True)
        return 2

    # As server.py does before it spawns anything. DF's Lua writes the anchor,
    # the agent updates it, and they are different users sharing one group; at
    # the default 022 the second one to touch a file cannot write it.
    os.umask(0o002)

    stub_r2()
    save_root = saves.ROOT / saves.SAVE
    save_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fixture) as tar:
        tar.extractall(save_root, filter='data')
    folders = [p.name for p in save_root.iterdir() if p.is_dir()]
    check('fixture unpacked into DF\'s real save directory', len(folders) == 1, str(folders))
    folder = folders[0]

    subprocess.Popen(['Xvfb', ':99', '-screen', '0', '1280x800x24', '-nolisten', 'tcp'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await asyncio.sleep(3)
    subprocess.Popen(['./dwarfort'], cwd=saves.ROOT,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await dfhack.wait_ready(timeout=180)
    check('DFHack answers before any fortress is loaded', True)

    # 1. unattended load
    loaded = await load_fortress(folder)
    check('loadstep reached a loaded fortress from the title screen', loaded)
    if not loaded:
        return 1
    state = await dfhack.probe()
    check('DF reports a fortress in fortress mode', state['map'] and state['fort'], json.dumps(state))

    # 2. the verbs answer from the live fort
    status = dfk('status')
    check('dfk status reports a real date and population',
          'DATE:' in status and 'POPULATION:' in status, status.splitlines()[:1])
    where = dfk('where')
    anchor_line = next((l for l in where.splitlines() if l.startswith('ANCHOR:')), '')
    check('dfk where reports an anchor', bool(anchor_line), anchor_line)
    # Under the fortress's OWN directory, not the shared root. Composed from the
    # identity the game reports rather than from a glob, so a verb writing into
    # the wrong fortress's directory -- or back into the flat layout -- fails
    # here instead of passing on whatever file happened to be there
    # (EXECUTIVE-CORE.md 11.6).
    identity = (await dfhack.probe())['identity']
    key = f'{identity["id1"]}-{identity["id2"]}-{identity["site"]}' if identity else '?'
    fortdir = saves.ROOT / saves.HARNESS / 'forts' / key
    anchor_file = fortdir / 'state' / 'anchor'
    check('the anchor was persisted under this fortress\'s own directory',
          anchor_file.is_file(), str(anchor_file))
    check('the harness recorded which fortress that directory belongs to',
          (fortdir / 'site').is_file()
          and f'site={identity["site"]}' in (fortdir / 'site').read_text(),
          str(fortdir / 'site'))
    check('nothing was written into the shared root the flat layout used',
          not (saves.ROOT / saves.HARNESS / 'state').exists(),
          str(saves.ROOT / saves.HARNESS / 'state'))
    anchor = anchor_file.read_text() if anchor_file.is_file() else ''
    check('dfk look reads the anchor back', 'ANCHOR:' in dfk('look'), dfk('look').splitlines()[:1])

    # 2b. the Lua bridge and the agent's scratch path.
    #
    # dfeval is what the agent is told to fall back to when dfhack-run dies, so
    # a broken one is only discovered at the moment everything else has already
    # failed. It was vendored with its /opt working directory intact and would
    # have exited 1 on every call here.
    evaluated = subprocess.run(['/app/dfkit/lib/dfeval'], input='p(6*7)\n',
                               capture_output=True, text=True, timeout=60)
    check('the dfeval bridge answers from inside the game', '42' in evaluated.stdout,
          (evaluated.stdout + evaluated.stderr).strip()[:120])
    walked = subprocess.run(['/app/dfkit/lib/dfeval'], capture_output=True, text=True, timeout=60,
                            input='local n = 0 for _ in utils.listpairs(df.global.world.jobs.list) '
                                  'do n = n + 1 end p("JOBS", n)\n')
    check('dfeval has utils loaded, so a linked list walks without a require',
          bool(re.search(r'JOBS\t\d+', walked.stdout)) and 'ERROR' not in walked.stdout,
          walked.stdout.strip()[:120])
    screen = subprocess.run(['/app/dfkit/lib/dfscreen'], capture_output=True,
                            text=True, timeout=60)
    check('dfscreen renders the tile buffer', 'focus:' in screen.stdout,
          (screen.stdout + screen.stderr).strip().splitlines()[:1])

    # The turn's scratch directory, added SEARCH-LAST. Search-first would let a
    # scratch dfkit/status.lua answer `dfk status`, which is the harness lying
    # to the player through the search path.
    # Under the fortress's own directory, where a turn's scratch actually goes.
    # At the shared root it left an empty `harness/scratch` behind, and the next
    # restore's migration then reported it as an unattributable flat directory
    # -- a real alarm, raised by the test that was checking for it.
    scratch = fortdir / 'scratch' / 'probe'
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / 'probeonly.lua').write_text('print("SCRATCH-RAN")\n')
    (scratch / 'status.lua').write_text('print("SHADOWED")\n')
    added = subprocess.run(['/app/dfkit/lib/dfeval'], text=True, capture_output=True,
                           timeout=60,
                           input=f'print(dfhack.internal.addScriptPath("{scratch}", false))\n')
    check('a scratch directory can be added to the script path', 'true' in added.stdout,
          added.stdout.strip()[:120])
    ran = dfhack.strip(await dfhack.run('probeonly'))
    check('a script written in scratch is runnable', 'SCRATCH-RAN' in ran, ran[:120])
    check('a scratch script cannot shadow a real verb',
          'DATE:' in dfk('status'), dfk('status').splitlines()[:1])
    removed = subprocess.run(['/app/dfkit/lib/dfeval'], text=True, capture_output=True,
                             timeout=60,
                             input=f'print(dfhack.internal.removeScriptPath("{scratch}"))\n')
    check('the scratch directory comes back off the path again', 'true' in removed.stdout,
          removed.stdout.strip()[:120])
    shutil.rmtree(scratch)

    # THE SCREEN VERBS REFUSE, and refuse audibly.
    #
    # A person may be looking at this game through the browser, so every verb
    # that drives DF's interface takes the screen lock first. This rig has no
    # server, so there is no lock to take -- which makes it the right place to
    # prove the OTHER half: that a verb which cannot take the screen presses
    # nothing and says so. The failure mode being guarded is a half-worked menu
    # that reads afterwards like nothing was attempted.
    #
    # The success path needs a server and a live client, and is checked in
    # test_integration.py 5c.
    for verb in (('gui', 'pick', '10', '10'), ('gui', 'click', 'Stocks'),
                 ('trade', 'open'), ('trade', 'request')):
        code, text = dfk_full(*verb)
        check(f'`dfk {" ".join(verb)}` refuses when the screen cannot be taken',
              code == 3 and 'did NOT happen' in text, f'rc={code}: {text.strip()[:120]}')
    focus_after = dfhack.strip(await dfhack.run('dfkit/guipoke', 'focus')).strip()
    check('and nothing was pressed: the game is still on the map',
          focus_after == 'dwarfmode/Default', focus_after)

    # THE MAP CLICK IS DEAD, and this is the check that would have caught it.
    #
    # Selecting a building used to synthesise a map click: it reported
    # `clicked 93,104` and selected NOTHING -- view_sheets.open stayed false and
    # the focus stayed dwarfmode/Default -- so `dfk trade` has never once
    # reached a caravan, and said so in words that read like the fortress's
    # fault rather than the tool's. Nothing in this suite pressed a building, so
    # nothing went red. Selecting now writes the BUILDING view sheet directly.
    # An agent filed this from production; see /opt/JOURNAL.md 71.
    said = dfhack.strip(await dfhack.run('dfkit/tradeopen')).strip()
    picked = dfhack.strip(await dfhack.run('dfkit/guipoke', 'focus')).strip()
    check('selecting the depot OPENS its sheet, rather than reporting that it did',
          'ViewSheets/BUILDING/TradeDepot' in picked, f'{said[:60]} -> {picked}')
    # Put the game back on the map: every check below this reads the screen.
    await dfhack.run('lua', 'df.global.game.main_interface.view_sheets.open = false')
    back = dfhack.strip(await dfhack.run('dfkit/guipoke', 'focus')).strip()
    check('and the sheet is closed again afterwards', back == 'dwarfmode/Default', back)
    # ...and the halves of those verbs that only READ still answer, without a
    # lock and without stopping anybody's game.
    code, text = dfk_full('trade', 'status')
    check('`dfk trade status` still reads the game', 'did NOT happen' not in text,
          text.strip().splitlines()[:1])
    code, text = dfk_full('gui', 'buttons')
    check('`dfk gui buttons` still reads the screen',
          code == 0 and 'did NOT happen' not in text, text.strip().splitlines()[:1])

    # The agent's one-way channel out. It was dispatched but never defined in
    # the port, so every `dfk report` died with "cmd_report: command not found".
    filed = dfk('report', 'the probe filed this')
    reports = list(Path('/tmp/test-r2-fortress/agent').glob('*.json'))
    check('dfk report files a harness issue in diagnostic storage',
          len(reports) == 1 and json.loads(reports[0].read_text()).get('problem') == 'the probe filed this',
          filed.strip().splitlines()[:1])

    # ...and the channel has to survive its own storage being down, because the
    # agent most likely to meet an unreachable endpoint is the one already
    # fighting the tooling, which is who this verb is for (JOURNAL 49, 69).
    # Port 9 is discard: nothing listens, so the connection is refused at once.
    kept = saves.ROOT / saves.HARNESS / 'harness-reports.md'
    before = kept.stat().st_size if kept.exists() else 0
    down = subprocess.run([DFK, 'report', 'the probe filed this with storage down'],
                          capture_output=True, text=True, timeout=120,
                          env={**os.environ, 'DIAGNOSTICS_URL': 'http://127.0.0.1:9'})
    said = ' '.join((down.stdout + down.stderr).split())
    check('dfk report keeps the report when diagnostic storage is unreachable',
          down.returncode == 0 and 'kept in the container' in said and kept.exists()
          and kept.stat().st_size > before
          and 'the probe filed this with storage down' in kept.read_text(),
          f'rc={down.returncode}: {said[:110]}')
    # It used to hand the agent a urllib traceback, mid-turn, in the one verb
    # that exists for when everything else is already going wrong.
    check('and it does not hand the agent a traceback', 'Traceback' not in said, said[:110])

    # 2d. TIME MUST PASS -- and the verb must say so when it does not.
    #
    # A fortress can load, answer every check above, and still be unable to
    # survive a single tick. That state reads as perfect health to all of them,
    # because they only ever ask "is it alive?" and never "does it work?".
    #
    # `dfk run` is also the one verb whose success message could be computed
    # from the request instead of the outcome -- it has returned "Advanced 1
    # day(s)" having moved a single tick. So it is checked twice: that a normal
    # advance moves the clock, and that the tick range it PRINTS is the range
    # the clock actually shows.
    def tick():
        return int(re.sub(r'\D', '', dfk('raw', 'dfkit/tick')) or -1)

    before = tick()
    code, text = dfk_full('run', '1')
    after = tick()
    check('dfk run advances the clock', code == 0 and after > before,
          f'rc={code} tick {before} -> {after}: {text.strip().splitlines()[:1]}')
    check('the fortress is still alive after time passed', tick() >= 0)
    check('dfk run reports the tick range the clock actually shows',
          f'[tick {before} -> {after}]' in text, text.strip().splitlines()[:1])
    # Its cleanup trap once named a local that was gone by the time it fired,
    # and every run ended on "request_id: unbound variable" -- on the agent's
    # screen, after the report.
    check('and it ends without a shell error', 'unbound variable' not in text,
          text.strip()[-120:])

    # ...and now break the advance and require the failure to be reported as one.
    #
    # The stub goes in through addScriptPath(dir, TRUE) -- search-first, the
    # very shadowing the harness forbids -- because that is the only way to
    # replace a root-owned harness script from a test running as `dwarf`, and
    # running this test as root would make the ownership checks below pass for
    # the wrong reason. It is removed again in the same breath, and the check
    # after proves the real script came back.
    shadow = fortdir / 'scratch' / 'shadow' / 'dfkit'
    shadow.mkdir(parents=True, exist_ok=True)
    (shadow / 'unpause.lua').write_text('print("STUBBED tick=" .. df.global.cur_year_tick)\n')
    front = shadow.parent
    try:
        subprocess.run(['/app/dfkit/lib/dfeval'], text=True, capture_output=True, timeout=60,
                       input=f'print(dfhack.internal.addScriptPath("{front}", true))\n')
        stubbed = dfhack.strip(await dfhack.run('dfkit/unpause'))
        check('the stub is what unpause resolves to now', 'STUBBED' in stubbed, stubbed[:80])
        dfk('raw', 'dfkit/pause')
        # A run whose clock cannot move no longer ends on its own: since 8041700
        # it has no window, so that a run waiting on a player is never cut
        # short. Waiting for it here was a five-minute timeout in every tier-2
        # run. What can be checked in bounded time is the half that matters --
        # it must not report a day that did not pass -- so it is watched for
        # twenty seconds, several game days at the speed the run above moved
        # at, and then stopped.
        stuck_at = tick()
        process = subprocess.Popen([DFK, 'run', '1'], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        try:
            stdout, stderr = process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            process.terminate()
            stdout, stderr = process.communicate(timeout=60)
        text = stdout + stderr
        check('dfk run does not report a day that did not pass', 'Advanced' not in text,
              f'rc={process.returncode}: {text.strip()[:160]}')
        check('and the clock really did stand still', 0 <= tick() - stuck_at <= 2,
              f'tick {stuck_at} -> {tick()}')
        # A stopped run never gets to hand the speed back.
        dfk('raw', 'dfkit/fastforward', '100')
    finally:
        subprocess.run(['/app/dfkit/lib/dfeval'], text=True, capture_output=True, timeout=60,
                       input=f'print(dfhack.internal.removeScriptPath("{front}"))\n')
        shutil.rmtree(front, ignore_errors=True)
    check('the real unpause came back',
          'STUBBED' not in dfhack.strip(await dfhack.run('dfkit/unpause')))
    dfk('raw', 'dfkit/pause')

    # 2f. THE CLOCK BELONGS TO WHOEVER IS WATCHING.
    #
    # Everything above ran with no server answering, which is the agent-alone
    # regime: `dfk run` closes menus, fast-forwards, insists through DF's
    # re-pauses and leaves the fortress paused. With a player connected every
    # one of those is an act against someone else's game. The difference is not
    # a flag to be read back -- it is whether pause_state is where the player
    # left it when the verb returns.
    state, stub = clock_owner_stub('player')
    STUB = 'http://127.0.0.1:8099'
    try:
        async def paused():
            return (await dfhack.probe())['paused']

        async def fps():
            return dfhack.strip(await dfhack.run('lua', 'print("@@" .. df.global.enabler.fps)'))

        # (a) The player has paused to think. The agent must not start their
        #     fortress again -- and must not pretend that it did.
        dfk('raw', 'dfkit/pause')
        process = subprocess.Popen([DFK, 'run', '1'], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True,
                                   env={**os.environ, 'DFK_SERVER': STUB})
        for _ in range(100):
            if state['timeRequest']:
                break
            await asyncio.sleep(.05)
        check('with a player watching, a paused game is left paused',
              await paused() is True, 'the waiting command changed pause_state')
        check('and the player receives a time request',
              bool(state['timeRequest']) and state['timeRequest']['days'] == 1
              and state['timeRequest']['state'] == 'paused', state['timeRequest'])
        check('and the agent remains blocked while it is paused',
              process.poll() is None, f'rc={process.poll()}')
        # A disconnect hands the clock back; the same invocation must finish,
        # rather than leaving a stranded request behind.
        state['timeOwner'] = 'agent'
        stdout, stderr = process.communicate(timeout=300)
        code, text = process.returncode, stdout + stderr
        check('and it finishes after the clock becomes available',
              code == 0 and 'Advanced' in text, f'rc={code}: {text.strip()[:150]}')
        check('and its notification is cleared', state['timeRequest'] is None,
              state['timeRequest'])

        # (a2) A run that GIVES UP part way must take its notice down too. That
        #      cleanup is an EXIT trap, which fires after cmd_run has returned;
        #      while the trap named cmd_run's local id it found nothing there,
        #      dropped nothing, and the request stood for the rest of the turn
        #      -- refusing every later `dfk run` in it as a conflict. A post the
        #      server refuses is the early return a test can force.
        dfk('raw', 'dfkit/pause')
        state['timeOwner'] = 'player'
        process = subprocess.Popen([DFK, 'run', '1'], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True,
                                   env={**os.environ, 'DFK_SERVER': STUB})
        for _ in range(100):
            if state['timeRequest']:
                break
            await asyncio.sleep(.05)
        posted = bool(state['timeRequest'])
        state['refusePosts'] = True
        try:
            stdout, stderr = process.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            process.terminate()
            stdout, stderr = process.communicate(timeout=60)
        state['refusePosts'] = False
        text = stdout + stderr
        check('a run that gives up part way takes its time request down with it',
              posted and process.returncode == 1 and state['timeRequest'] is None,
              f'posted={posted} rc={process.returncode} request={state["timeRequest"]}')
        check('and says so without a shell error', 'unbound variable' not in text,
              text.strip()[-120:])

        # (b) The player is playing. Time passes on its own, the agent watches
        #     it pass -- and the fortress is still RUNNING when the verb
        #     returns. The old code paused at the end of every run, which is
        #     the version of this that a player would have met first: the game
        #     stops dead each time the agent takes a turn.
        state['timeOwner'] = 'player'
        dfk('raw', 'dfkit/unpause')
        speed = await fps()
        code, text = dfk_full('run', '1', server=STUB, timeout=300)
        check('with a player watching, time still passes',
              code == 0 and 'Advanced' in text, f'rc={code}: {text.strip().splitlines()[:1]}')
        # DF can re-pause itself on an announcement inside that game day, and
        # under this regime the agent is right to leave it paused -- the player
        # is the one who unpauses. So the claim is the narrower true one: if the
        # run was not cut short, the game is still running.
        stalled = 'Advanced only' in text
        check('THE FORTRESS IS NOT PAUSED OUT FROM UNDER THE PLAYER',
              stalled or (await paused()) is False,
              'DF re-paused itself mid-run; not the agent' if stalled else '')
        check('and the game speed was never touched', await fps() == speed, f'{speed}')

        # (c) Nobody is watching, so the agent may drive -- including the pause
        #     at the end, which is right when it is nobody's game but its own.
        state['timeOwner'] = 'agent'
        dfk('raw', 'dfkit/unpause')
        code, text = dfk_full('run', '1', server=STUB, timeout=300)
        check('alone, the agent advances the clock as before',
              code == 0 and 'Advanced' in text, f'rc={code}: {text.strip().splitlines()[:1]}')
        check('alone, the fortress is left paused', await paused() is True)
    finally:
        stub.shutdown()
    dfk('raw', 'dfkit/pause')

    # 2e. `dfk cancel` edits the job list by hand, so what it REFUSES matters
    # more than what it does: the bug it exists to repair is a building holding
    # a pointer to a freed job, and a cancel that guesses makes another one.
    for args, want in ((('cancel', '999999'), 'no building'), (('cancel',), 'usage:')):
        code, text = dfk_full(*args)
        check(f'`dfk {" ".join(args)}` refuses in words', code != 0 and want in text,
              f'rc={code}: {text.strip()[:120]}')
    audit = dfk('audit')
    check('dfk audit answers with a DANGLING count', 'DANGLING:' in audit,
          audit.strip().splitlines()[:1])
    check('no building in the fixture points at a freed job', 'DANGLING: 0' in audit,
          [l for l in audit.splitlines() if l.startswith('DANGLING')])

    # 2f. retirement, which is a harness state and not a DF action.
    #
    # Nothing here touches the game: the fortress stays loaded, stays bound and
    # keeps answering every verb afterwards, because "retired" says the story is
    # over and not that the save is gone (EXECUTIVE-CORE.md 11.7, C6). What is
    # worth measuring is the two ways it could lie -- filing the RUNNING game's
    # final numbers under a fortress that is not it, and deleting the records it
    # exists to preserve.
    code, text = dfk_full('fort')
    check('dfk fort names the loaded fortress and calls it active',
          code == 0 and key in text and 'active' in text, text.strip()[:120])

    marker = fortdir / 'retired'
    code, text = dfk_full('fort', '--retire', '--note', 'the fixture, for a test')
    check('dfk fort --retire writes a marker', code == 0 and marker.is_file(),
          f'rc={code}: {text.strip()[:120]}')
    recorded = marker.read_text() if marker.is_file() else ''
    check('the marker records when, in the world and out of it',
          'retired=' in recorded and 'game_date=' in recorded, recorded.replace('\n', ' | '))
    # Against `dfk status`'s own numbers rather than against a shape: a final
    # population that does not match the fortress it claims to describe is the
    # fabricated record this whole file is about.
    population = next((l[len('POPULATION: '):] for l in dfk('status').splitlines()
                       if l.startswith('POPULATION: ')), '')
    check('the final population is the one the fortress actually reports',
          f'final_population={population}' in recorded and bool(population),
          f'{population!r} vs {recorded.replace(chr(10), " | ")}')
    check('the note the player gave is kept', 'note=the fixture, for a test' in recorded,
          recorded.replace('\n', ' | '))
    check('retiring deleted nothing: the fortress still has its state',
          anchor_file.is_file() and (fortdir / 'site').is_file(), str(fortdir))
    check('a retired fortress still answers its verbs',
          'DATE:' in dfk('status'), dfk('status').splitlines()[:1])
    code, text = dfk_full('fort', '--retire')
    check('retiring twice is refused rather than overwriting the record',
          code != 0 and 'already retired' in text, f'rc={code}: {text.strip()[:100]}')

    # THE FICTION GUARD. A dormant fortress is one this container has files for
    # and no game loaded of -- so the only figures available are the RUNNING
    # game's, and they belong to a different fortress. Recording them would be
    # inventing a fortress's last day. The key below is forged, which is exactly
    # right: what is being measured is the guard, not an identity.
    dormant = saves.ROOT / saves.HARNESS / 'forts' / '9-9-9'
    dormant.mkdir(parents=True, exist_ok=True)
    (dormant / 'site').write_text('id1=9\nid2=9\nsite=9\nname=Nowhere\nworld=Elsewhere\n')
    code, text = dfk_full('fort', '--retire', '9-9-9')
    kept = (dormant / 'retired').read_text() if (dormant / 'retired').is_file() else ''
    check('a fortress that is not loaded can still be retired by key',
          code == 0 and 'retired=' in kept, f'rc={code}: {text.strip()[:100]}')
    check('and it is NOT given the running game\'s final numbers',
          'final_population' not in kept and 'game_date' not in kept,
          kept.replace('\n', ' | '))
    code, text = dfk_full('fort', '--retire', '1-1-1')
    # `filed under` and not `no fortress`: the second is also what require_site
    # says when nothing is loaded, so a check on it would pass for a reason that
    # has nothing to do with the key.
    check('a key this container has no fortress for is refused',
          code != 0 and 'filed under' in text, f'rc={code}: {text.strip()[:100]}')

    listing = dfk('forts')
    check('dfk forts lists both fortresses and marks the loaded one',
          f'* {key}' in listing and '9-9-9' in listing, listing.strip()[:200])
    check('dfk forts says which are retired', listing.count('retired') >= 2,
          listing.strip()[:200])

    code, text = dfk_full('fort', '--unretire', '9-9-9')
    check('unretiring removes the marker and nothing else',
          code == 0 and not (dormant / 'retired').exists() and (dormant / 'site').is_file(),
          f'rc={code}: {text.strip()[:100]}')
    # The live fortress stays retired on purpose: section 5 checks that the
    # record survives the R2 round trip, which is the whole of what C6 promises.

    # 3. quicksave WITH a fortress loaded -- the path the README leaves untested
    try:
        origin = await dfhack.save_now()
        check('quicksave completes with a fortress loaded', True, str(origin))
    except Exception as error:
        check('quicksave completes with a fortress loaded', False, repr(error))

    # 4. the round trip
    manifest = await saves.backup(origin='quicksave')
    check('a snapshot was published', bool(manifest.get('snapshot')), json.dumps(manifest)[:120])

    # Empty the directories rather than removing them: /opt/df is root-owned now,
    # so `dwarf` cannot unlink a directory sitting directly in it -- and a fresh
    # container looks exactly like this anyway, with the Dockerfile's empty
    # harness/ and whatever DF has written since.
    def empty(directory):
        for child in directory.iterdir():
            shutil.rmtree(child) if child.is_dir() else child.unlink()

    empty(saves.ROOT / saves.HARNESS)
    empty(save_root)
    check('harness state and saves are gone before the restore',
          not anchor_file.exists() and not any(save_root.iterdir()))

    await saves.restore()
    check('the save came back', (save_root / folder).is_dir())
    check('the harness directory came back', anchor_file.is_file(), str(anchor_file))
    check('the anchor survived the round trip unchanged',
          anchor_file.is_file() and anchor_file.read_text() == anchor,
          f'{anchor!r} -> {anchor_file.read_text() if anchor_file.is_file() else None!r}')
    # C6 in one check: the record of a fortress being over outlives the
    # container that was told about it. The marker is under the harness
    # directory, so it rides the same archive the anchor does -- but "it should
    # be covered" and "it came back" are different claims, and only one of them
    # is evidence.
    check('the retirement record came back with the fortress',
          marker.is_file() and marker.read_text() == recorded,
          f'{recorded!r} -> {marker.read_text() if marker.is_file() else None!r}')
    dfk('fort', '--unretire', key)   # leave the fixture as it was found

    # 5. and it came back SHARED.
    #
    # tarfile extracting as a non-root user cannot set ownership, and the `data`
    # filter strips the setgid bit, so a restore quietly hands the whole harness
    # directory to whoever ran it. Nothing shows at restore time: it surfaces one
    # turn later as an agent that can read the fortress's anchor and not update
    # it, on a fortress that worked perfectly before it was put away.
    harness_gid = grp.getgrnam('harness').gr_gid
    restored = [saves.ROOT / saves.HARNESS, anchor_file]
    check('the restored harness directory belongs to the shared group',
          all(p.stat().st_gid == harness_gid for p in restored),
          str([(p.name, grp.getgrgid(p.stat().st_gid).gr_name) for p in restored]))
    check('the restored harness state is writable by both principals',
          all(p.stat().st_mode & statmod.S_IWGRP for p in restored),
          str([(p.name, oct(p.stat().st_mode)) for p in restored]))
    check('the restored harness directory is setgid again',
          bool((saves.ROOT / saves.HARNESS).stat().st_mode & statmod.S_ISGID),
          oct((saves.ROOT / saves.HARNESS).stat().st_mode))

    print(('\nFAILED: ' + ', '.join(fails)) if fails else '\nALL CHECKS PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
