"""Tier 3: one real turn, with a real model, against a real fortress.

Every other test in this repo stubs the agent out -- `PLAY_BIN=/bin/echo` where
the model goes -- because a test that spends money cannot run on every build.
That leaves exactly one thing unproven, and it is the thing the whole harness
exists for: that an instruction in English reaches a model, comes back as tool
calls, and changes the fortress. This test is the play-test for that, and it
costs a few cents each time it runs.

It also stands up the DEPLOYED shape of the key, which is otherwise only
observable after a deploy. In production the container never holds a
credential: `enableInternet` is false, the Worker is the only route out, and it
attaches `Authorization` itself. The bridge below plays the Worker's part --
same allowlist, same replacement, same streaming -- so the placeholder path is
exercised here rather than discovered in production.

Opt-in twice on purpose, because the failure mode is a surprise bill:

  docker run --rm -e PLAY_LIVE=1 \\
    -v /path/to/fixture.tar.gz:/fixture.tar.gz:ro \\
    -v /path/to/openrouter.key:/live-key:ro \\
    cloud-fortress:local python3 /app/test_live.py

/live-key must be readable by the game's user and by nobody else -- uid 1001,
mode 0600. That it is unreadable to the agent is one of the things asserted.
"""
import asyncio, json, os, re, subprocess, sys, tarfile, time
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, '/app')
import dfhack, saves, server
from test_fortress import check, dfk, dfk_full, load_fortress, stub_r2, fails

LIVE_KEY = Path(os.environ.get('LIVE_KEY', '/live-key'))
FIXTURE = Path(os.environ.get('FIXTURE', '/fixture.tar.gz'))
INSTRUCTION = os.environ.get('LIVE_INSTRUCTION',
                             'Dig a small dining hall near the fortress entrance.')
# What the container is given instead of a key. Must match src/index.ts.
PLACEHOLDER = 'sk-worker-attaches-the-real-key'
BRIDGE_PORT = 8091


async def worker_bridge(key, seen):
    """The Worker's outbound handler, as a local server.

    Deliberately a copy of the real thing rather than an approximation: the same
    two permitted paths, the same unconditional replacement of Authorization,
    and the response streamed back rather than buffered, because a turn's reply
    arrives as server-sent events and a proxy that waits for the end of it is a
    turn that looks dead for a minute.
    """
    session = aiohttp.ClientSession()

    async def handler(request):
        path = request.path
        permitted = ((request.method == 'POST' and path == '/api/v1/chat/completions')
                     or (request.method == 'GET' and path == '/api/v1/models'))
        seen.append({'method': request.method, 'path': path,
                     'sent': request.headers.get('Authorization'),
                     'permitted': permitted})
        if not permitted:
            return web.Response(status=403, text='Not a permitted model request')
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in ('host', 'authorization', 'content-length')}
        headers['Authorization'] = f'Bearer {key}'
        async with session.request(request.method, f'https://openrouter.ai{request.path_qs}',
                                   headers=headers, data=request.content) as upstream:
            out = web.StreamResponse(status=upstream.status, headers={
                'content-type': upstream.headers.get('content-type', 'application/json')})
            await out.prepare(request)
            async for chunk in upstream.content.iter_any():
                await out.write(chunk)
            await out.write_eof()
            return out

    app = web.Application()
    app.router.add_route('*', '/{path:.*}', handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', BRIDGE_PORT).start()
    return runner


async def game_snapshot():
    """Three numbers out of the live game: the clock, the buildings, the jobs.

    Evidence rather than an assertion -- what a model does with an instruction
    is the model's business, and a turn that surveys first and digs second has
    not failed. But numbers that moved are the shortest proof that something
    reached the map.

    Deliberately O(1)-ish. The first version of this counted dig designations by
    walking every tile of every map block, which is ten million userdata reads
    through the RPC; it did not come back, and a probe that hangs turns a live
    test into a timeout with no output.
    """
    #
    # The designated-block count is the one that matters on a fortress with no
    # miners -- and this project's fixture is one. A dig order is a write to the
    # MAP; whether anyone ever picks up a pick is a separate question about
    # dwarves, so a fort that cannot dig still shows that the order landed.
    # Per BLOCK and not per tile: 23,040 blocks against 5.9M tiles is the
    # difference between a probe and a hang.
    lua = ('local jobs=0 local link=df.global.world.jobs.list.next '
           'while link do jobs=jobs+1 link=link.next end '
           'local dug=0 for _,b in ipairs(df.global.world.map.map_blocks) do '
           'if b.flags.designated then dug=dug+1 end end '
           'print(df.global.cur_year_tick, #df.global.world.buildings.all, jobs, dug)')
    try:
        out = await asyncio.wait_for(dfhack.run('lua', lua), timeout=30)
    except (asyncio.TimeoutError, Exception) as error:
        return f'(unreadable: {error})'
    numbers = re.findall(r'\d+', dfhack.strip(out))
    if len(numbers) < 4:
        return f'(unreadable: {dfhack.strip(out)[:80]})'
    return (f'tick {numbers[0]}, {numbers[1]} buildings, {numbers[2]} jobs, '
            f'{numbers[3]} map blocks carrying designations')


async def main():
    if os.environ.get('PLAY_LIVE') != '1':
        print('REFUSING: this test calls a real model and spends real money.\n'
              'Set PLAY_LIVE=1 if that is what you meant.', flush=True)
        return 2
    if not LIVE_KEY.is_file():
        print(f'FATAL: no OpenRouter key at {LIVE_KEY}. Mount one read-only.', flush=True)
        return 2
    if not FIXTURE.is_file():
        print(f'FATAL: no fixture at {FIXTURE}.', flush=True)
        return 2

    os.umask(0o002)
    key = LIVE_KEY.read_text().strip()

    # --- the key the agent is allowed to see is not a key --------------------
    #
    # The placeholder goes through the real place_api_key(), so what the turn
    # reads is written by the code that writes it in production.
    os.environ['OPENROUTER_API_KEY'] = PLACEHOLDER
    check('the server places a keyfile for the agent', server.place_api_key())
    # Asserted from the filesystem and not by trying to read it as the agent:
    # this test runs as the game's user, sudoers grants it nothing but the turn
    # script, and `su agent` would fail for want of a password -- which would
    # make this check pass without proving anything at all.
    stat = LIVE_KEY.stat()
    check('the real key is readable by the game\'s user alone',
          stat.st_uid == os.getuid() and not stat.st_mode & 0o077,
          f'uid={stat.st_uid} mode={oct(stat.st_mode & 0o777)}')
    check('what the agent CAN read is a placeholder',
          server.KEYFILE.read_text().strip() == PLACEHOLDER)

    seen = []
    await worker_bridge(key, seen)
    await stub_r2()

    # --- a fortress to act on ------------------------------------------------
    save_root = saves.ROOT / saves.SAVE
    save_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(FIXTURE) as tar:
        tar.extractall(save_root, filter='data')
    folder = next(p.name for p in save_root.iterdir() if p.is_dir())
    subprocess.Popen(['Xvfb', ':99', '-screen', '0', '1280x800x24', '-nolisten', 'tcp'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await asyncio.sleep(3)
    subprocess.Popen(['./dwarfort'], cwd=saves.ROOT,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await dfhack.wait_ready(timeout=180)
    check('loadstep reached a loaded fortress', await load_fortress(folder))
    state = await dfhack.probe()
    check('a fortress is loaded and in fortress mode', state['map'] and state['fort'],
          json.dumps(state))

    before = await game_snapshot()
    print(f'\n--- asking for: {INSTRUCTION}\n--- before the turn: {before}\n', flush=True)

    # --- the turn ------------------------------------------------------------
    #
    # Invoked as the game's user, which is what server.py is, so `play`'s own
    # re-exec through sudo into the agent's uid -- and the env_keep list that
    # carries OPENROUTER_BASE_URL across that hop -- are part of what runs here.
    started = time.monotonic()
    session_id = f'live-{int(started)}'
    #
    # Spawned through asyncio and NOT subprocess.run: the bridge above serves
    # from this same event loop, so a blocking wait here is a loop that cannot
    # answer the request the turn is making -- the test would hang against its
    # own proxy and time out looking exactly like a model that never replied.
    child = await asyncio.create_subprocess_exec(
        '/app/dfkit/play', INSTRUCTION,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={**os.environ,
             'OPENROUTER_BASE_URL': f'http://127.0.0.1:{BRIDGE_PORT}/api/v1',
             'PLAY_SESSION': session_id})
    try:
        stdout, stderr = await asyncio.wait_for(
            child.communicate(), timeout=int(os.environ.get('LIVE_TIMEOUT', 1800)))
    except asyncio.TimeoutError:
        child.kill()
        stdout, stderr = b'', b'the turn did not finish inside LIVE_TIMEOUT'
    turn = subprocess.CompletedProcess(
        'play', child.returncode if child.returncode is not None else -1,
        stdout.decode(errors='replace'), stderr.decode(errors='replace'))
    elapsed = time.monotonic() - started

    print(f'\n--- the turn ran for {elapsed:.0f}s and exited {turn.returncode}')
    print('--- what it reported:\n' + (turn.stdout.strip() or '(nothing)'))
    if turn.stderr.strip():
        print('--- and on stderr:\n' + turn.stderr.strip()[:3000], flush=True)

    check('the turn exited cleanly', turn.returncode == 0, f'rc={turn.returncode}')
    check('the turn reported what it did', bool(turn.stdout.strip()))

    # --- the model was reached, and through the Worker's shape ---------------
    check('the agent talked to a model', bool(seen), f'{len(seen)} requests')
    check('every request the agent made was on the allowlist',
          all(request['permitted'] for request in seen),
          ', '.join(sorted({f"{r['method']} {r['path']}" for r in seen})))
    check('the agent sent the placeholder, not a key',
          all(request['sent'] == f'Bearer {PLACEHOLDER}' for request in seen),
          f"{ {r['sent'] and r['sent'][:24] for r in seen} }")

    # --- it acted on the fortress, rather than only talking about it ---------
    # Globbed, not composed: pi writes <its own UTC stamp>_<session id>.jsonl,
    # so the file is not named what the session is called. A path built from the
    # session id alone finds nothing and reads as a turn that left no record.
    # forts/*/sessions: which fortress is this container's business, not this
    # check's, and there is exactly one in it.
    found = sorted(Path('/opt/df/harness').glob(f'forts/*/sessions/*{session_id}.jsonl'))
    transcript = found[0] if found else None
    calls = 0
    if transcript:
        for line in transcript.read_text().splitlines():
            calls += line.count('"toolCall') + line.count('"tool_call')
    check('the turn left a transcript', transcript is not None, str(transcript))
    check('the turn actually called tools', calls > 0, f'{calls} tool-call records')

    after = await game_snapshot()
    print(f'\n--- before the turn: {before}\n--- after the turn:  {after}', flush=True)
    print('--- the fortress now says:\n' + dfk('status'), flush=True)

    print(('\nFAILED: ' + ', '.join(fails)) if fails else '\nALL CHECKS PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
