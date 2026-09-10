import json
import os
from pathlib import Path
import tempfile
import unittest
from aiohttp import web
from aiohttp.test_utils import TestServer
import saves


class SaveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        saves.ROOT = Path(self.directory.name)
        self.objects = {}
        self.fail_upload = False
        async def storage(request):
            if request.method == 'PUT':
                if self.fail_upload and 'part-' in request.path:
                    return web.Response(status=503)
                self.objects[request.path] = await request.read()
                return web.Response(status=204)
            return web.Response(body=self.objects.get(request.path), status=200 if request.path in self.objects else 404)
        app = web.Application(client_max_size=20 * 1024 * 1024)
        app.router.add_route('*', '/{path:.*}', storage)
        self.server = TestServer(app)
        await self.server.start_server()
        saves.BASE = str(self.server.make_url('')).rstrip('/')
        (saves.ROOT / saves.SAVE / 'region1').mkdir(parents=True)

    async def asyncTearDown(self):
        await self.server.close()
        self.directory.cleanup()

    async def test_empty_bucket_is_new_game(self):
        self.assertIsNone(await saves.restore())

    async def test_legacy_snapshot_is_ignored_not_fatal(self):
        # A snapshot from before the save-path fix must not block startup by
        # tripping the unexpected-path guard; it simply holds no fortress.
        (saves.ROOT / saves.SAVE / 'region1/world.sav').write_bytes(b'fort')
        await saves.backup()
        manifest = json.loads(self.objects['/latest.json'])
        del manifest['layout']
        self.objects['/latest.json'] = json.dumps(manifest).encode()
        self.assertIsNone(await saves.restore())

    async def test_empty_save_is_never_published_as_a_backup(self):
        # The original bug: DF saves elsewhere, so save/ was empty, and an
        # archive of nothing uploaded happily and reported "Backed up to R2".
        with self.assertRaises(saves.NoSaveData):
            await saves.backup()
        self.assertNotIn('/latest.json', self.objects)

    async def test_origin_round_trips_and_defaults(self):
        (saves.ROOT / saves.SAVE / 'region1/world.sav').write_bytes(b'fort')
        await saves.backup(origin='quicksave')
        self.assertEqual((await saves.restore())['origin'], 'quicksave')
        # Snapshots written before origin existed still restore, as clean exits.
        manifest = json.loads(self.objects['/latest.json'])
        del manifest['origin']
        self.objects['/latest.json'] = json.dumps(manifest).encode()
        self.assertEqual((await saves.restore())['origin'], 'clean-exit')

    async def test_multichunk_roundtrip_and_failed_publish(self):
        target = saves.ROOT / saves.SAVE / 'region1/world.sav'
        original = os.urandom(saves.CHUNK_SIZE + 1024)
        target.write_bytes(original)
        await saves.backup()
        committed = self.objects['/latest.json']
        self.assertEqual(len(json.loads(committed)['parts']), 2)
        target.write_bytes(b'new data')
        self.fail_upload = True
        with self.assertRaises(Exception):
            await saves.backup()
        self.assertEqual(self.objects['/latest.json'], committed)
        await saves.restore()
        self.assertEqual(target.read_bytes(), original)

    async def test_corruption_rejected_before_extract(self):
        target = saves.ROOT / saves.SAVE / 'region1/world.sav'
        target.write_bytes(b'original')
        await saves.backup()
        manifest = json.loads(self.objects['/latest.json'])
        self.objects[manifest['parts'][0]['path']] = b'corrupt'
        target.write_bytes(b'local')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            await saves.restore()
        self.assertEqual(target.read_bytes(), b'local')


if __name__ == '__main__':
    unittest.main()
