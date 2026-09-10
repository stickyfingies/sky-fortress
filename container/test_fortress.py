"""Tier 2: the round trip that proves harness state survives a restart.

Everything else in this repo's test suite runs against DF with no fortress
loaded, because DF has no headless worldgen or embark. That is enough for the
save paths it was written for and useless for the executive core, where every
verb needs a loaded map. This test closes that gap by RESTORING a fixture
fortress rather than generating one.

What it proves, in order:

  1. A save on disk can be loaded unattended -- loadstep clicks the title screen.
  2. The verbs answer from the live fort, and `dfk where` persists an anchor.
  3. quicksave works WITH A FORTRESS LOADED. The README records this path as
     covered only up to "no fortress loaded"; this is the play-test it asks for.
  4. A backup carries the harness directory, and a restore brings the anchor
     back with the same value. Without that, every container restart silently
     forgets where the fortress entrance is (EXECUTIVE-CORE.md 2.2).

Needs a fixture: FIXTURE=/path/to/save.tar.gz inside the container, holding one
save folder. It fails loudly without one rather than skipping -- a test that
quietly does nothing is the failure this project exists to avoid.
"""
import asyncio, json, os, re, shutil, subprocess, sys, tarfile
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
    out = subprocess.run([DFK, *args], capture_output=True, text=True, timeout=120)
    return re.sub(r'\x1b\[[0-9;]*m', '', out.stdout + out.stderr)


async def stub_r2():
    """The private R2 bridge, as a local directory. Same shape as
    scripts/local-container.py; inlined so this test runs on its own."""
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

    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_route('*', '/{path:.*}', handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', 8090).start()
    return runner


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

    await stub_r2()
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
    anchor_file = saves.ROOT / saves.HARNESS / 'state' / 'anchor'
    check('the anchor was persisted, not just printed', anchor_file.is_file(), str(anchor_file))
    anchor = anchor_file.read_text() if anchor_file.is_file() else ''
    check('dfk look reads the anchor back', 'ANCHOR:' in dfk('look'), dfk('look').splitlines()[:1])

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

    print(('\nFAILED: ' + ', '.join(fails)) if fails else '\nALL CHECKS PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
