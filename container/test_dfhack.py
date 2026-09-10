"""wait_for_save's state machine, exercised without needing a fortress.

The live bug (a save that completed but never reported completion) was invisible
to every other test here, because none of them can embark. Stubbing the two
things wait_for_save observes -- the save directory's mtime and DF's own flags --
covers the logic that decides "the fortress is safely on disk".
"""
import asyncio
import unittest

import dfhack


class WaitForSaveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved = (dfhack.SAVE_TIMEOUT, dfhack.QUIET_FOR, dfhack.newest_mtime, dfhack.probe)
        dfhack.SAVE_TIMEOUT, dfhack.QUIET_FOR = 4, 0.2
        self.mtime = 100.0
        self.state = {'paused': False, 'request': False, 'timer': 0,
                      'stage': 0, 'map': True, 'fort': True}
        dfhack.newest_mtime = lambda: self.mtime
        async def probe():
            return dict(self.state)
        dfhack.probe = probe

    def tearDown(self):
        dfhack.SAVE_TIMEOUT, dfhack.QUIET_FOR, dfhack.newest_mtime, dfhack.probe = self.saved

    async def test_nonzero_stage_does_not_block_completion(self):
        # Regression: save_progress.stage is not zero at rest -- quicksave.lua
        # zeroes it by hand before requesting -- so gating on it hung until the
        # timeout even though DF had finished writing the save.
        self.state['stage'] = 7
        self.mtime = 101.0
        self.assertEqual(await dfhack.wait_for_save(100.0), 101.0)

    async def test_unconsumed_request_never_reports_success(self):
        # DF never took the request, so nothing was saved: timing out is right.
        self.state['request'] = True
        self.mtime = 101.0
        with self.assertRaisesRegex(dfhack.DFHackError, 'Timed out'):
            await dfhack.wait_for_save(100.0)

    async def test_absent_writes_time_out_and_say_so(self):
        with self.assertRaises(dfhack.DFHackError) as caught:
            await dfhack.wait_for_save(100.0)
        self.assertIn('wrote=False', str(caught.exception))

    async def test_waits_for_writing_to_stop(self):
        # A save still in progress must not be declared complete: returning the
        # final mtime proves it did not settle for an intermediate one.
        async def keep_writing():
            for _ in range(3):
                await asyncio.sleep(0.5)
                self.mtime += 1
        writer = asyncio.create_task(keep_writing())
        result = await dfhack.wait_for_save(100.0)
        await writer
        self.assertEqual(result, self.mtime)
        self.assertEqual(self.mtime, 103.0)

    async def test_rotation_lowering_the_newest_mtime_still_counts(self):
        # DF deletes older autosaves while writing, which can lower the maximum.
        self.mtime = 90.0
        self.assertEqual(await dfhack.wait_for_save(100.0), 90.0)


if __name__ == '__main__':
    unittest.main()
