"""Standalone Docker integration harness; emulates the private R2 HTTP bridge."""
import asyncio
from pathlib import Path
from aiohttp import web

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
    child = await asyncio.create_subprocess_exec('python3', '/app/server.py')
    await child.wait()

asyncio.run(main())
