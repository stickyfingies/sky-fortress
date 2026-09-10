"""Standalone Docker integration harness; emulates the private R2 HTTP bridge."""
import asyncio
import os
from pathlib import Path
from aiohttp import web

# A dfhack-run that fails while a flag file exists.
#
# test_integration.py has to prove that a save which cannot be confirmed leaves
# DF running rather than killing it, and the only way to prove it is to make the
# save genuinely fail. It used to chmod the real dfhack-run, which worked only
# while the game's uid owned the DF tree; root owns it now. The server runs in
# its own process, so breaking a Python reference in the test does nothing --
# the break has to be on the filesystem, and this is the part of the filesystem
# the test owns.
SHIM = Path('/tmp/dfhack-run-shim')
BREAK = Path('/tmp/dfhack-run.broken')


def install_shim():
    SHIM.write_text('#!/bin/sh\n'
                    f'[ -e "{BREAK}" ] && {{ echo "shim: broken on purpose" >&2; exit 1; }}\n'
                    'exec /opt/df/dfhack-run "$@"\n')
    SHIM.chmod(0o755)

async def storage(request):
    root = Path('/tmp/test-r2')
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

async def main():
    app = web.Application(client_max_size=20 * 1024 * 1024)
    app.router.add_route('*', '/{path:.*}', storage)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', 8090).start()
    install_shim()
    child = await asyncio.create_subprocess_exec(
        'python3', '/app/server.py', env={**os.environ, 'DFHACK_RUN': str(SHIM)})
    await child.wait()

asyncio.run(main())
