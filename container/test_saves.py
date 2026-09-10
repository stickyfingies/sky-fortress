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


class MigrateHarness(unittest.TestCase):
    """The flat harness directory becomes forts/<key>/, once, at restore.

    The deployed fortress has state, turns, sessions and a `site` file sitting
    directly under harness/. Getting this wrong is not a crash: it is a fortress
    that comes back from R2 having forgotten where its own entrance is, which
    surfaces a turn later as an agent digging from the wrong place.
    """

    SITE = 'id1=656510743\nid2=1242756465\nsite=247\nname=Tiristthibam\nworld=Osaorid\n'
    KEY = '656510743-1242756465-247'

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        saves.ROOT = Path(self.directory.name)
        self.root = saves.ROOT / saves.HARNESS
        self.root.mkdir(parents=True)

    def tearDown(self):
        self.directory.cleanup()

    def flat(self, site=True):
        (self.root / 'state').mkdir()
        (self.root / 'state' / 'anchor').write_text('12,34,56')
        (self.root / 'turns').mkdir()
        (self.root / 'turns' / 't1.json').write_text('{"session": "t1"}')
        (self.root / 'sessions').mkdir()
        if site:
            (self.root / 'site').write_text(self.SITE)

    def test_a_flat_harness_moves_under_its_own_key(self):
        self.flat()
        saves.migrate_harness()
        fort = self.root / 'forts' / self.KEY
        # Byte-identical, not merely present: the anchor is three numbers and a
        # rewritten one is a fortress digging somewhere else.
        self.assertEqual((fort / 'state' / 'anchor').read_text(), '12,34,56')
        self.assertEqual((fort / 'turns' / 't1.json').read_text(), '{"session": "t1"}')
        self.assertTrue((fort / 'sessions').is_dir())
        self.assertEqual((fort / 'site').read_text(), self.SITE)
        # And nothing left behind at the top, or the next run migrates a ghost.
        for name in ('state', 'turns', 'sessions', 'site'):
            self.assertFalse((self.root / name).exists(), name)

    def test_migrating_twice_changes_nothing(self):
        """Restore runs on every boot. The second one must be a no-op, not a
        merge of a fortress with itself."""
        self.flat()
        saves.migrate_harness()
        saves.migrate_harness()
        fort = self.root / 'forts' / self.KEY
        self.assertEqual((fort / 'state' / 'anchor').read_text(), '12,34,56')
        self.assertEqual(sorted(p.name for p in (self.root / 'forts').iterdir()), [self.KEY])

    def test_a_half_finished_move_is_completed_not_doubled(self):
        """`site` moves LAST, so a flat `site` still present means unfinished.
        Simulate a process that died between the two."""
        self.flat()
        fort = self.root / 'forts' / self.KEY
        (fort / 'state').mkdir(parents=True)
        (fort / 'state' / 'anchor').write_text('12,34,56')
        (self.root / 'state' / 'anchor').write_text('12,34,56')
        (self.root / 'state' / 'report_cursor').write_text('99')
        saves.migrate_harness()
        self.assertEqual((fort / 'state' / 'anchor').read_text(), '12,34,56')
        # The file only the flat side had came across rather than being dropped.
        self.assertEqual((fort / 'state' / 'report_cursor').read_text(), '99')
        self.assertTrue((fort / 'site').is_file())
        self.assertFalse((self.root / 'site').exists())
        # THE GHOST. The item both sides had is what stops the flat directory
        # emptying, and `site` moves regardless -- so a migration that leaves it
        # reports itself finished and every boot afterwards finds a flat `state`
        # with no `site` beside it and raises the unattributable alarm about a
        # directory this function left there. The new place is the newer of the
        # two: anything written since the last attempt was written THERE.
        self.assertFalse((self.root / 'state').exists(),
                         'the merged-from directory was left behind')
        saves.migrate_harness()
        self.assertEqual((fort / 'state' / 'anchor').read_text(), '12,34,56')
        self.assertEqual((fort / 'state' / 'report_cursor').read_text(), '99')
        self.assertEqual(sorted(path.name for path in (self.root / 'forts').iterdir()),
                         [self.KEY])

    def test_state_with_no_site_is_reported_and_left_alone(self):
        """The one case that cannot be attributed. Inventing a key for it would
        file one fortress's anchor under a name no fortress answers to."""
        self.flat(site=False)
        saves.migrate_harness()
        self.assertEqual((self.root / 'state' / 'anchor').read_text(), '12,34,56')
        self.assertFalse((self.root / 'forts').exists(),
                         'a key was invented for an unattributable directory')

    def test_a_site_file_that_names_nothing_is_not_guessed_at(self):
        self.flat()
        (self.root / 'site').write_text('name=Tiristthibam\n')
        saves.migrate_harness()
        self.assertFalse((self.root / 'forts').exists())
        self.assertTrue((self.root / 'state' / 'anchor').is_file())

    def test_nothing_to_migrate_is_not_an_error(self):
        saves.migrate_harness()
        self.assertFalse((self.root / 'forts').exists())


if __name__ == '__main__':
    unittest.main()
