"""The park lifecycle: what keeps a container alive, and what lets it go.

Unit-level and stubbed. There is no DF here and no HTTP -- the thing under test
is the bookkeeping, and the failure it guards against is one nobody sees happen:
a player closes the last tab while an agent turn is still working, and
PARK_GRACE later the container saves and shuts down underneath the turn.

Runs standalone: `python3 /app/test_turns.py`.
"""
import asyncio, os, sys, unittest
from unittest import mock

os.environ.setdefault('PARK_GRACE', '0.05')
sys.path.insert(0, '/app')
import server


class FakeProcess:
    """DF, as far as park() needs it: something killable that then exits."""
    def __init__(self):
        self.killed = False

    def kill(self):
        self.killed = True

    async def wait(self):
        return 0


def a_playing_game():
    game = server.Game()
    game.phase = 'playing'
    game.process = FakeProcess()
    return game


async def settle(seconds=0.4):
    """Long enough for a PARK_GRACE of 0.05 to elapse and park() to finish."""
    await asyncio.sleep(seconds)


# park() at the title screen takes the "nothing to save" branch and kills DF,
# which is the shortest real path through the function.
no_fortress = mock.AsyncMock(return_value={'map': False, 'fort': False,
                                           'paused': True, 'request': False,
                                           'timer': 0, 'stage': 0})


class ParkLifecycle(unittest.IsolatedAsyncioTestCase):

    async def test_last_viewer_leaving_parks(self):
        """The existing behaviour, restated so the rest has a baseline."""
        game = a_playing_game()
        game.viewer_joined()
        with mock.patch.object(server.dfhack, 'wait_ready', no_fortress):
            game.viewer_left()
            await settle()
        self.assertEqual(game.phase, 'parked')
        self.assertTrue(game.process.killed)

    async def test_a_turn_in_flight_blocks_the_park(self):
        """The bug this exists for: the tab closes, the turn is still working."""
        game = a_playing_game()
        game.viewer_joined()
        await game.turn_started()
        with mock.patch.object(server.dfhack, 'wait_ready', no_fortress):
            game.viewer_left()
            await settle()
        self.assertEqual(game.phase, 'playing')
        self.assertFalse(game.process.killed)

    async def test_the_park_happens_once_the_turn_ends(self):
        """Blocking must not mean never: the container still has to be able to
        go away, or a finished turn holds it open forever."""
        game = a_playing_game()
        game.viewer_joined()
        await game.turn_started()
        with mock.patch.object(server.dfhack, 'wait_ready', no_fortress):
            game.viewer_left()
            await settle()
            self.assertEqual(game.phase, 'playing')
            await game.turn_finished()
            await settle()
        self.assertEqual(game.phase, 'parked')

    async def test_a_turn_starting_during_the_grace_period_still_wins(self):
        """The countdown starts, and THEN a turn arrives. park() must notice on
        waking rather than acting on what was true when it was scheduled."""
        game = a_playing_game()
        game.viewer_joined()
        with mock.patch.object(server.dfhack, 'wait_ready', no_fortress):
            game.viewer_left()          # countdown begins
            await game.turn_started()         # ... and a turn arrives during it
            await settle()
        self.assertEqual(game.phase, 'playing')
        self.assertFalse(game.process.killed)

    async def test_a_turn_is_never_safe_to_stop(self):
        """The Worker decides whether to stop the container from this field."""
        game = a_playing_game()
        await game.turn_started()
        self.assertEqual(game.status()['turns'], 1)
        self.assertFalse(game.status()['safeToStop'])
        game.phase = 'parked'           # a phase that is normally stoppable
        self.assertFalse(game.status()['safeToStop'])

    async def test_a_turn_is_refused_once_the_fortress_is_gone(self):
        """The other half of claiming under the lock: if park() got there first,
        the turn must be told no rather than run against a dead DF."""
        game = a_playing_game()
        with mock.patch.object(server.dfhack, 'wait_ready', no_fortress):
            game.viewer_joined()
            game.viewer_left()
            await settle()
        self.assertEqual(game.phase, 'parked')
        with self.assertRaises(server.web.HTTPConflict):
            await game.turn_started()

    async def test_a_park_that_stood_down_can_park_again(self):
        """The stand-down has to leave no trace.

        park() clears its own handle when it stands down, and maybe_park() will
        not start a second task while one is outstanding. If the handle were left
        behind, the turn ending would find a stale task that had already returned
        and never schedule another -- a container that can never sleep again, and
        an unbounded bill for a fortress nobody is watching.
        """
        game = a_playing_game()
        game.viewer_joined()
        with mock.patch.object(server.dfhack, 'wait_ready', no_fortress):
            game.viewer_left()              # countdown starts...
            await game.turn_started()       # ...and a turn claims the fortress
            await settle()
            self.assertEqual(game.phase, 'playing')
            self.assertIsNone(game.park_task, 'a park that stood down left its handle behind')

            await game.turn_finished()      # nothing holds it open now
            await settle()
        self.assertEqual(game.phase, 'parked')


if __name__ == '__main__':
    unittest.main(verbosity=2)
