"""The park lifecycle: what keeps a container alive, and what lets it go.

Unit-level and stubbed. There is no DF here and no HTTP -- the thing under test
is the bookkeeping, and the failure it guards against is one nobody sees happen:
a player closes the last tab while an agent turn is still working, and
PARK_GRACE later the container saves and shuts down underneath the turn.

Runs standalone: `python3 /app/test_turns.py`.
"""
import asyncio, json, os, pathlib, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

os.environ.setdefault('PARK_GRACE', '0.05')
sys.path.insert(0, '/app')
import server

# Captured before anything patches it: TurnRunner stubs save_after_turn out
# for every other test, and one test needs the real one back.
real_save_after_turn = server.save_after_turn


class FakeProcess:
    """DF, as far as park() needs it: something killable that then exits."""
    def __init__(self, code=0):
        self.killed = False
        self.code = code

    def kill(self):
        self.killed = True

    async def wait(self):
        return self.code


def a_playing_game():
    game = server.Game()
    game.phase = 'playing'
    game.process = FakeProcess()
    return game


class a_request:
    """Just enough request for an endpoint that reads one path segment.

    The stop endpoint deliberately reads nothing else -- no body, no query, and
    no fortress identity (see stop_turn's docstring) -- so this is the whole of
    what it touches, and a fake that grew past it would be hiding a dependency.
    """
    def __init__(self, match_info):
        self.match_info = match_info


# THE REAL STOPPER, without the sudo hop. `container/dfkit/stop` is the program
# that ships; what is missing here is only the change of user, because the
# server and the turn run as ONE user in this file and the privilege boundary
# the hop exists to cross is not present. That is a genuine hole in these
# tests -- a stopper that simply called os.killpg would pass every one of them
# and fail in the image with EPERM -- and it is closed in test_agent.py, which
# runs as root and can be both users. See EXECUTIVE-CORE.md.
STOPPER = str(pathlib.Path(__file__).resolve().parent / 'dfkit' / 'stop')


async def settle(seconds=0.4):
    """Long enough for a PARK_GRACE of 0.05 to elapse and park() to finish."""
    await asyncio.sleep(seconds)


# park() at the title screen takes the "nothing to save" branch and kills DF,
# which is the shortest real path through the function.
no_fortress = mock.AsyncMock(return_value={'map': False, 'fort': False,
                                           'paused': True, 'request': False,
                                           'timer': 0, 'stage': 0})


class ParkLifecycle(unittest.IsolatedAsyncioTestCase):

    async def test_a_df_crash_uploads_diagnostics(self):
        game = a_playing_game()
        game.process = FakeProcess(139)
        with mock.patch.object(server.diagnostics, 'report_crash',
                               mock.AsyncMock(return_value='crash.json')) as upload:
            await game.watch()
        upload.assert_awaited_once()
        # The positional hand-off, asserted without freezing the signature: the
        # evidence this carries has grown twice already.
        self.assertEqual(upload.await_args.args, (139, {}))
        self.assertEqual(game.phase, 'crashed')
        self.assertIn('crash.json', game.error)

    async def test_a_diagnostic_upload_failure_still_records_the_crash(self):
        game = a_playing_game()
        game.process = FakeProcess(1)
        with mock.patch.object(server.diagnostics, 'report_crash',
                               mock.AsyncMock(side_effect=RuntimeError('R2 unavailable'))):
            await game.watch()
        self.assertEqual(game.phase, 'crashed')
        self.assertIn('could not be uploaded', game.error)

    async def test_a_crash_reports_what_became_of_the_siblings(self):
        """The datum the first production crash report did not have.

        DF exits 1 with nothing in any of its own logs when its X server dies,
        so "what happened to Xvfb" IS the question, and only Xvfb's own exit
        code answers it.
        """
        game = a_playing_game()
        game.process = FakeProcess(1)
        dead_display = mock.Mock(pid=42, returncode=-9)
        with (mock.patch.dict(server.SIBLINGS, {'xvfb': dead_display}, clear=True),
              mock.patch.object(server.diagnostics, 'report_crash',
                                mock.AsyncMock(return_value='crash.json')) as upload):
            await game.watch()
        self.assertEqual(upload.await_args.args, (1, {'xvfb': {'pid': 42, 'exit': -9}}))

    async def test_the_crash_document_carries_the_evidence_df_cannot(self):
        """Everything above mocks report_crash out ENTIRELY.

        That is right for watch()'s bookkeeping and wrong for the document: a
        field nothing asserts on is a field that can stop being collected
        without a single test going red. This one stubs only the upload and
        reads what would have been stored.
        """
        directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        (directory / 'xvfb.log').write_text('x' * 40000)
        stored = {}

        # `name` is not optional decoration: report_crash stamps ONCE now and
        # hands the filename to put(), so a stub that cannot take it is a stub
        # that lies about the call it is standing in for.
        async def capture(kind, document, name=None):
            stored.update(document)
            stored['_name'] = name
            return 'crash.json'

        with (mock.patch.dict(os.environ, {'DFK_HARNESS': str(directory)}),
              mock.patch.object(server.diagnostics, 'put', capture)):
            await server.diagnostics.report_crash(
                1, {'xvfb': {'pid': 42, 'exit': -9}},
                harness={'kept': 3, 'tail': 'the harness said this'},
                transcript={'session': 'abc', 'tail': 'the agent was here'})
        # One stamp, two uses: the filename and `created` describe one moment.
        self.assertTrue(stored['_name'].startswith(stored['created'][:10].replace('-', '')))
        self.assertIn('the harness said this', stored['harness']['tail'])
        self.assertIn('the agent was here', stored['turn']['tail'])
        self.assertEqual(stored['exitCode'], 1)
        self.assertEqual(stored['siblings'], {'xvfb': {'pid': 42, 'exit': -9}})
        # Whether the X socket was there, and whether the kernel OOM-killed
        # anything -- neither is knowable from a single file DF writes.
        self.assertIn('present', stored['display'])
        self.assertIn('oom_kill', stored['memory'])
        # Collected, and capped smaller than DF's own logs.
        self.assertEqual(stored['harnessLogs']['xvfb']['size'], 40000)
        self.assertEqual(len(stored['harnessLogs']['xvfb']['tail']),
                         server.diagnostics.SIBLING_TAIL)

    async def test_the_harness_remembers_what_it_said_and_which_turn_was_running(self):
        """The two collectors themselves, rather than their pass-through.

        Tee has to remember AND still print -- a tee that swallowed the output
        would take `wrangler tail` down with it and nothing above would notice.
        turn_tail() has to find the turn from the PIN, because the usual route
        (identify()) asks DF, and DF is what died.
        """
        directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        turns = directory / 'forts' / 'fort-1' / 'turns'
        turns.mkdir(parents=True)
        (turns / 'abc.log').write_text('the agent was here')
        (directory / '.pin').write_text('key=fort-1\nsession=abc\nstarted=then\n')

        class Sink:
            text = ''

            def write(self, text):
                self.text += text
                return len(text)

        sink = Sink()
        server.HARNESS_OUTPUT.clear()
        server.Tee(sink).write('the harness said this\n')
        self.assertEqual(sink.text, 'the harness said this\n')  # still forwarded
        self.assertIn('the harness said this', server.harness_tail()['tail'])

        with mock.patch.object(server, 'HARNESS', directory):
            turn = server.turn_tail()
            self.assertEqual((turn['key'], turn['session'], turn['started']),
                             ('fort-1', 'abc', 'then'))
            self.assertIn('the agent was here', turn['tail'])
            # No turn running is an ANSWER, not a failure: the crash handler
            # must not throw on the commonest case of all.
            (directory / '.pin').unlink()
            self.assertEqual(server.turn_tail(), {})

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


class KeyPlacement(unittest.IsolatedAsyncioTestCase):
    """A misplaced secret must not be able to take the fortress down.

    It did. `place_api_key()` writes into a directory the image creates at BUILD
    time under /run -- which the deployed runtime replaces with a fresh tmpfs, so
    at RUN time it is not there and the game's user cannot create it. The
    PermissionError escaped out of aiohttp's startup context, the server never
    opened its port, and the platform reported only "crashed while checking for
    ports". Every local test passed, because locally /run is the image's own.

    The path is fixed. This is about the other half: the agent being unable to
    play is not a reason the player cannot.
    """

    def setUp(self):
        self.directory = pathlib.Path(tempfile.mkdtemp())
        os.environ['OPENROUTER_API_KEY'] = 'sk-test-not-a-real-key'

    def tearDown(self):
        os.environ.pop('OPENROUTER_API_KEY', None)
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_a_placed_key_is_readable_by_the_group_and_nobody_else(self):
        keyfile = self.directory / 'nested' / 'openrouter.key'
        with mock.patch.object(server, 'KEYFILE', keyfile):
            self.assertTrue(server.place_api_key())
        self.assertEqual(keyfile.read_text(), 'sk-test-not-a-real-key')
        self.assertEqual(keyfile.stat().st_mode & 0o777, 0o640)
        self.assertNotIn('OPENROUTER_API_KEY', os.environ,
                         'the key stayed in the environment every child inherits')

    def test_a_key_that_cannot_be_placed_does_not_raise(self):
        unwritable = self.directory / 'locked'
        unwritable.mkdir(mode=0o500)
        with mock.patch.object(server, 'KEYFILE', unwritable / 'sub' / 'key'):
            try:
                placed = server.place_api_key()
            except Exception as error:      # noqa: BLE001 - the point of the test
                self.fail(f'startup would have died: {error!r}')
        self.assertFalse(placed, 'an unplaced key reported as placed')

    async def test_startup_survives_a_keyfile_it_cannot_write(self):
        """The invariant that actually matters: the server still comes up."""
        unwritable = self.directory / 'locked'
        unwritable.mkdir(mode=0o500, exist_ok=True)
        with (mock.patch.object(server, 'KEYFILE', unwritable / 'sub' / 'key'),
              mock.patch.object(server.saves, 'restore', mock.AsyncMock(return_value=None)),
              mock.patch.object(server, 'HARNESS', self.directory)):
            server.place_api_key()
            await server.restore_game()
        self.assertEqual(server.game.phase, 'ready')


class TurnRunner(unittest.IsolatedAsyncioTestCase):
    """What happens around the subprocess, which is where the failures live.

    Nothing here runs a model or needs a key: `play` is replaced by a two-line
    shell script. The turn script's own behaviour is tested elsewhere; what is
    under test here is that a turn always ends up either visibly running or with
    an exit status, and that the fortress is released exactly once whatever it
    does.
    """

    def setUp(self):
        self.directory = pathlib.Path(tempfile.mkdtemp())
        self.play = self.directory / 'play'
        self.play.write_text('#!/bin/sh\n'
                             'echo "designated 40 tiles"\n'
                             'echo "a warning nobody asked for" >&2\n'
                             'exit ${STUB_RC:-0}\n')
        self.play.chmod(0o755)
        # A key, not a turns directory: records are filed per fortress now
        # (EXECUTIVE-CORE.md 11.6), so the fixture has to name one the way the
        # server does.
        self.key = '1-2-3'
        self.patches = [
            mock.patch.object(server, 'HARNESS', self.directory),
            mock.patch.object(server, 'PLAY', str(self.play)),
            mock.patch.object(server, 'STOP', [STOPPER]),
            mock.patch.object(server, 'game', a_playing_game()),
            # The save is its own path with its own tests; here it must only be
            # called, and called at the right moment.
            mock.patch.object(server, 'save_after_turn', mock.AsyncMock(return_value='skipped')),
        ]
        for patch in self.patches:
            patch.start()
        os.environ.pop('STUB_RC', None)

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        # The running-turn slot is module state, and a test that left one behind
        # would hand the next test a stop button aimed at a dead pid.
        server.running_turn = None
        shutil.rmtree(self.directory, ignore_errors=True)

    @property
    def turns(self):
        return server.turns_dir(self.key)

    def record(self, session):
        return json.loads((self.turns / f'{session}.json').read_text())

    async def test_a_finished_turn_leaves_a_record_and_a_log(self):
        await server.game.turn_started()
        await server.run_turn(self.key, 't1', 'dig us a dining hall')
        record = self.record('t1')
        self.assertEqual(record['exit'], 0)
        self.assertEqual(record['instruction'], 'dig us a dining hall')
        # The REPORT is stdout alone. Merging the streams is what once let a
        # startup warning count as a turn's output, so a turn that produced
        # nothing read as a success.
        self.assertIn('designated 40 tiles', record['report'])
        self.assertNotIn('a warning nobody asked for', record['report'])
        log = (self.turns / 't1.log').read_text()
        self.assertIn('designated 40 tiles', log)
        self.assertIn('a warning nobody asked for', log)
        self.assertTrue(log.rstrip().endswith('=== exit 0 ==='), log)
        self.assertEqual(server.game.turns, 0, 'the fortress was never released')

    async def test_a_failed_turn_is_recorded_as_failed(self):
        os.environ['STUB_RC'] = '3'
        await server.game.turn_started()
        await server.run_turn(self.key, 't1', 'dig us a dining hall')
        self.assertEqual(self.record('t1')['exit'], 3)
        self.assertIn('=== exit 3 ===', (self.turns / 't1.log').read_text())

    async def test_a_turn_that_never_starts_is_not_left_running(self):
        """The worst outcome is a record that says "running" for ever, because
        nothing afterwards contradicts it."""
        with mock.patch.object(server, 'PLAY', str(self.directory / 'not-a-program')):
            await server.game.turn_started()
            await server.run_turn(self.key, 't1', 'dig us a dining hall')
        self.assertEqual(self.record('t1')['exit'], 127)
        self.assertEqual(server.game.turns, 0, 'a turn that never ran held the fortress')

    async def test_the_save_happens_before_the_fortress_is_released(self):
        """Order, not existence.

        A second request arriving during the save must be refused as "a turn is
        already running" -- during a save the phase is not 'playing', so a
        release-first ordering would tell the caller there is no game, and send
        whoever reads it looking for a crash that never happened.
        """
        seen = {}

        async def watch_the_save():
            # What a real save looks like from outside: the turn still held,
            # and the phase no longer 'playing'. Faking the phase is the whole
            # point -- with 'playing' left in place the refusal comes out right
            # for the wrong reason and the ordering is never really tested.
            seen['turns'] = server.game.turns
            seen['refusal'] = None
            server.game.phase = 'saving'
            try:
                await server.game.turn_started()
            except server.web.HTTPConflict as conflict:
                seen['refusal'] = conflict.text
            finally:
                server.game.phase = 'playing'
            return 'backed-up'

        with mock.patch.object(server, 'save_after_turn', watch_the_save):
            await server.game.turn_started()
            await server.run_turn(self.key, 't1', 'dig us a dining hall')
        self.assertEqual(seen['turns'], 1, 'the turn was released before the save')
        self.assertEqual(seen['refusal'], 'A turn is already running.')
        self.assertEqual(self.record('t1')['save'], 'backed-up')

    async def test_a_good_save_does_not_make_a_live_fortress_stoppable(self):
        """The success path, which is the one that had nobody watching it.

        backup() leaves the phase 'backed-up' -- correct after DF exits, wrong
        here, because DF is still running and 'backed-up' is a phase the Worker
        reads as safe to stop. So a turn that ended WELL would hand the next
        idle check permission to kill a live fortress, and stop park() from ever
        firing. Nothing else asserts it: every other test in this class replaces
        save_after_turn wholesale.
        """
        manifest = {'created': '2026-01-01T00:00:00Z', 'origin': 'quicksave'}
        with (mock.patch.object(server, 'save_after_turn', real_save_after_turn),
              mock.patch.object(server.dfhack, 'save_now', mock.AsyncMock()),
              mock.patch.object(server.saves, 'backup',
                                mock.AsyncMock(return_value=manifest))):
            await server.game.turn_started()
            await server.run_turn(self.key, 't1', 'dig us a dining hall')
        self.assertEqual(self.record('t1')['save'], 'backed-up')
        self.assertEqual(server.game.phase, 'playing')
        self.assertFalse(server.game.status()['safeToStop'],
                         'a running fortress was left safe to stop')

    async def test_a_second_turn_is_refused_while_one_is_running(self):
        await server.game.turn_started()
        with self.assertRaises(server.web.HTTPConflict) as refusal:
            await server.game.turn_started()
        self.assertEqual(refusal.exception.text, 'A turn is already running.')

    async def test_stopping_a_turn_kills_the_whole_tree_not_just_the_top(self):
        """THE ORPHAN, which is the only failure a stop button really has.

        A turn is `play` (a shell script) which runs `pi` and waits. Bash does
        not forward signals to its children, so a stop aimed at the process the
        server holds kills the script and leaves the agent running -- and the
        server then writes the record, clears the pin and releases the claim
        for a turn that is still designating. The next turn is admitted against
        a fortress the first agent is still playing, which is the interleaving
        the claim exists to prevent.

        The fake here has that shape on purpose: a parent that waits on a
        marked grandchild. The assertion is about the GRANDCHILD.
        """
        mark = f'turn-probe-{os.getpid()}'
        # `sh -c ... <mark>` sets $0, so the mark is in the child's command line
        # and `pgrep -f` can find it. A bare `sleep 120 <mark>` is not a running
        # process at all -- sleep rejects the argument -- and the test would
        # then pass by having nothing to kill.
        #
        # >/dev/null 2>&1 IS PART OF THE FIXTURE, not tidiness. Real `play`
        # gives pi neither of the server's pipes: stdout goes into `out=$(pi
        # ...)` and stderr into a temp file. So when play dies the server sees
        # EOF and CARRIES ON -- writes the record, clears the pin, admits the
        # next turn -- while the orphan is still playing. That is the whole
        # hazard. A grandchild left holding the server's stdout instead makes
        # run_turn hang on the pump, which is a different bug with a different
        # symptom, and an orphan test that trips over it never reaches the
        # assertion it exists for.
        self.play.write_text('#!/bin/sh\n'
                             f'sh -c "sleep 120" {mark} >/dev/null 2>&1 &\n'
                             'wait\n')
        self.play.chmod(0o755)
        alive = lambda: subprocess.run(['pgrep', '-f', mark],
                                       capture_output=True).returncode == 0

        await server.game.turn_started()
        turn = asyncio.create_task(server.run_turn(self.key, 't-stop', 'dig'))
        for _ in range(100):                      # until the grandchild exists
            if alive():
                break
            await asyncio.sleep(0.05)
        self.assertTrue(alive(), 'the fixture never started its grandchild')

        request = a_request(match_info={'session': 't-stop'})
        await server.stop_turn(request)
        await asyncio.wait_for(turn, timeout=30)

        # The whole point. `pgrep` and not the exit code: a turn whose top-level
        # process died reports an exit either way, which is exactly how the
        # broken version looks correct.
        for _ in range(40):
            if not alive():
                break
            await asyncio.sleep(0.05)
        self.assertFalse(alive(), 'the agent is still running with nothing holding it')

        record = self.record('t-stop')
        self.assertTrue(record['stopped'], 'the record does not say it was stopped')
        self.assertIn('Stopped by you', record['report'])
        self.assertIsNotNone(record['exit'])
        self.assertEqual(server.running_turn, None, 'the slot outlived the turn')
        self.assertEqual(server.game.turns, 0, 'the fortress was not released')

    async def test_stopping_a_turn_that_is_not_running_is_a_404_not_a_kill(self):
        """The crossing race: the turn ended between the last poll and the click.

        Nothing is wrong, so nothing may be signalled -- least of all a pid the
        kernel has since handed to someone else.
        """
        await server.game.turn_started()
        await server.run_turn(self.key, 't-done', 'dig')
        with self.assertRaises(web.HTTPNotFound):
            await server.stop_turn(a_request(match_info={'session': 't-done'}))

    async def test_a_stop_aimed_at_another_turn_does_not_stop_this_one(self):
        """The name in the request is the turn that gets stopped, or none is.

        A stop that means "whatever is running" stops the turn that started
        after the one the player was looking at.
        """
        mark = f'turn-probe-other-{os.getpid()}'
        self.play.write_text('#!/bin/sh\n'
                             f'sh -c "sleep 120" {mark} >/dev/null 2>&1 &\n'
                             'wait\n')
        self.play.chmod(0o755)
        alive = lambda: subprocess.run(['pgrep', '-f', mark],
                                       capture_output=True).returncode == 0
        await server.game.turn_started()
        turn = asyncio.create_task(server.run_turn(self.key, 't-mine', 'dig'))
        for _ in range(100):
            if alive():
                break
            await asyncio.sleep(0.05)
        self.assertTrue(alive())
        with self.assertRaises(web.HTTPNotFound):
            await server.stop_turn(a_request(match_info={'session': 't-theirs'}))
        self.assertTrue(alive(), 'a stop aimed elsewhere killed this turn')
        await server.stop_turn(a_request(match_info={'session': 't-mine'}))
        await asyncio.wait_for(turn, timeout=30)

    async def test_a_stop_that_failed_is_not_written_down_as_a_stop(self):
        """A stopper that could not stop must not leave `Stopped by you` behind.

        The flags are set BEFORE the signal, for the crossing race -- the turn
        ending on its own a moment after a click the player really did make.
        But a stopper that exits non-zero is the opposite case: nothing was
        stopped, the turn very likely runs on and finishes by itself, and the
        record it writes would claim the player ended a turn the player did not
        end. Stopping is one of two things a turn's history can say about how it
        ended, so getting it wrong is not cosmetic.
        """
        self.play.write_text('#!/bin/sh\nsleep 1\necho went on without you\n')
        self.play.chmod(0o755)
        await server.game.turn_started()
        turn = asyncio.create_task(server.run_turn(self.key, 't-nostop', 'dig'))
        for _ in range(100):
            if server.running_turn:
                break
            await asyncio.sleep(0.05)
        self.assertIsNotNone(server.running_turn, 'the turn never started')

        with mock.patch.object(server, 'STOP', ['/bin/false']):
            with self.assertRaises(web.HTTPInternalServerError):
                await server.stop_turn(a_request(match_info={'session': 't-nostop'}))

        await asyncio.wait_for(turn, timeout=30)
        record = self.record('t-nostop')
        self.assertFalse(record.get('stopped'),
                         'a turn nothing managed to stop is recorded as stopped')
        self.assertNotIn('Stopped by you', record['report'])
        self.assertIn('went on without you', record['report'])

    async def test_a_turn_the_container_died_under_is_marked_lost(self):
        self.turns.mkdir(parents=True)
        server.write_record(self.key, {'session': 't1', 'instruction': 'dig', 'exit': None,
                                       'started': 'then', 'finished': None,
                                       'report': '', 'save': None})
        server.sweep_turns()
        record = self.record('t1')
        self.assertEqual(record['exit'], -1)
        self.assertIn('container stopped', record['report'])

    async def test_startup_closes_out_a_turn_the_container_died_under(self):
        """The sweep has to be WIRED, not merely present. A restore that forgets
        to call it leaves the previous container's turn showing as running for
        the rest of the fortress's life, and nothing else ever contradicts it."""
        self.turns.mkdir(parents=True)
        server.write_record(self.key, {'session': 't1', 'instruction': 'dig', 'exit': None,
                                       'started': 'then', 'finished': None,
                                       'report': '', 'save': None})
        with mock.patch.object(server.saves, 'restore', mock.AsyncMock(return_value=None)):
            await server.restore_game()
        self.assertEqual(server.game.phase, 'ready')
        self.assertEqual(self.record('t1')['exit'], -1)

    async def test_the_sweep_reaches_every_fortress_not_the_loaded_one(self):
        """At boot there IS no loaded fortress -- DF is not running yet -- so a
        sweep that asked which one would sweep nothing. A container that died
        under a turn on A and comes back to B leaves A's record saying "running"
        for ever, and nothing ever looks at it again (EXECUTIVE-CORE.md 11.6)."""
        for key in ('1-2-3', '9-9-9'):
            server.turns_dir(key).mkdir(parents=True)
            server.write_record(key, {'session': 't1', 'instruction': 'dig',
                                      'exit': None, 'started': 'then',
                                      'finished': None, 'report': '', 'save': None})
        server.sweep_turns()
        for key in ('1-2-3', '9-9-9'):
            record = json.loads((server.turns_dir(key) / 't1.json').read_text())
            self.assertEqual(record['exit'], -1, key)

    async def test_pruning_one_fortress_leaves_another_alone(self):
        """KEEP_TURNS is a bound per fortress. Global, a busy fortress evicts a
        quiet one's entire history without either being over the limit."""
        other = '9-9-9'
        server.turns_dir(other).mkdir(parents=True)
        server.write_record(other, {'session': 't000', 'exit': 0})
        self.turns.mkdir(parents=True)
        for i in range(server.KEEP_TURNS + 5):
            server.write_record(self.key, {'session': f't{i:03d}', 'exit': 0})
        server.prune_turns(self.key)
        self.assertTrue((server.turns_dir(other) / 't000.json').is_file(),
                        "pruning one fortress reached into another's records")

    async def test_old_turns_are_pruned(self):
        self.turns.mkdir(parents=True)
        for i in range(server.KEEP_TURNS + 5):
            server.write_record(self.key, {'session': f't{i:03d}', 'exit': 0})
            (self.turns / f't{i:03d}.log').write_text('x')
        server.prune_turns(self.key)
        kept = sorted(path.stem for path in self.turns.glob('*.json'))
        self.assertEqual(len(kept), server.KEEP_TURNS)
        self.assertNotIn('t000', kept)
        self.assertFalse((self.turns / 't000.log').exists(),
                         'the record went and its log stayed behind')


    async def test_a_save_that_raises_does_not_fail_the_turn(self):
        """The turn's work is already in the fortress by the time the save runs.

        A save that throws -- R2 unreachable, a fortress that will not quicksave
        -- must be recorded as a failed CHECKPOINT, not as a failed turn, and it
        must not leave the phase somewhere the container reads as stoppable.
        This branch used to be covered by tier 2 running a turn at the title
        screen, where no save was possible; a turn now needs a fortress, so the
        only thing left that reaches it is a save that actually fails.
        """
        with (mock.patch.object(server, 'save_after_turn', real_save_after_turn),
              mock.patch.object(server.game, 'save_and_back_up',
                                mock.AsyncMock(side_effect=RuntimeError('R2 said no')))):
            await server.game.turn_started()
            await server.run_turn(self.key, 't1', 'dig us a dining hall')
        record = self.record('t1')
        self.assertEqual(record['exit'], 0, 'a failed save took the turn down with it')
        self.assertTrue(str(record['save']).startswith('failed'), record['save'])
        self.assertIn('R2 said no', record['save'])
        self.assertEqual(server.game.phase, 'playing')
        self.assertEqual(server.game.turns, 0, 'a failed save held the fortress')


class TurnEndpoints(unittest.IsolatedAsyncioTestCase):
    """The same turn, driven over HTTP through the real route table.

    Tier 2 used to be the only place a turn was POSTed, and it ran at the title
    screen with PLAY_BIN=/bin/echo -- so the transport was proved and the
    fortress never was. A turn needs a key now, and tier 2 has no fortress in
    the container that check runs in, so the round trip moved here, where the
    identity can be stubbed and the key is real (EXECUTIVE-CORE.md 11.6).

    `make_app(startup=False)` is the route table without the cleanup context
    that raises Xvfb, x11vnc and DF. The handlers are the same objects the
    container serves; nothing here is a stand-in for them.
    """

    IDENTITY = {'id1': 1, 'id2': 2, 'site': 3, 'name': 'Boatmurdered', 'world': 'Osaorid'}

    async def asyncSetUp(self):
        self.directory = pathlib.Path(tempfile.mkdtemp())
        self.play = self.directory / 'play'
        # It copies the pin out as it runs, which is the only moment the claim
        # can be observed from outside: the pin is written before the turn
        # spawns and removed when it ends, so a test that looks before or after
        # sees nothing either way. This is the turn script's own view of which
        # fortress it belongs to, taken with the real file on disk.
        self.play.write_text(
            f'#!/bin/sh\ncat {self.directory}/.pin > {self.directory}/pin-seen 2>&1\n'
            'echo "designated 40 tiles"\nexit 0\n')
        self.play.chmod(0o755)
        self.key = '1-2-3'
        self.probe = mock.AsyncMock(return_value={
            'map': True, 'fort': True, 'paused': True, 'request': False,
            'timer': 0, 'stage': 0, 'identity': self.IDENTITY})
        self.patches = [
            mock.patch.object(server, 'HARNESS', self.directory),
            mock.patch.object(server, 'PLAY', str(self.play)),
            mock.patch.object(server, 'STOP', [STOPPER]),
            mock.patch.object(server, 'game', a_playing_game()),
            mock.patch.object(server.dfhack, 'probe', self.probe),
            mock.patch.object(server, 'save_after_turn', mock.AsyncMock(return_value='skipped')),
            # PARK_GRACE is 0.05s for the whole file, because ParkLifecycle
            # needs it short. Here it is a race these tests lose 4 runs in 20:
            # turn_finished() starts the countdown, the park lands while the
            # assertions are still running, and `identify()` -- which answers
            # None for any phase but `playing` -- makes
            # /api/turns/<session>/log reply "No fortress is loaded". Nothing in
            # this class is about parking, so the countdown never gets to fire.
            #
            # Measured, not assumed, and the first measurement was wrong: 20 of
            # 20 green with this line, 16 of 20 without it, each arm identified
            # by the line number its own failure reports (EXECUTIVE-CORE.md
            # 11.9). An earlier tally scored a "fixed" arm that was silently
            # running the unfixed file and concluded this does nothing.
            mock.patch.object(server, 'PARK_GRACE', 600),
        ]
        for patch in self.patches:
            patch.start()
        self.client = TestClient(TestServer(server.make_app(startup=False)))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        for patch in self.patches:
            patch.stop()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def test_a_turn_posted_over_http_is_recorded_and_its_log_read_back(self):
        response = await self.client.post('/api/turn', json={'instruction': 'dig us a dining hall'})
        self.assertEqual(response.status, 202, await response.text())
        session = (await response.json())['session']

        record = {}
        for _ in range(100):
            listed = await (await self.client.get('/api/turns')).json()
            record = next((t for t in listed['turns'] if t['session'] == session), {})
            if record.get('exit') is not None:
                break
            await asyncio.sleep(0.05)
        self.assertEqual(record.get('exit'), 0, record)
        self.assertIn('designated 40 tiles', record['report'])
        # Filed under the fortress that was loaded when the turn was admitted,
        # which is the whole reason the key is sampled before the spawn.
        self.assertTrue((server.turns_dir(self.key) / f'{session}.json').is_file())
        self.assertEqual(listed['fortress'], self.key)

        log = await (await self.client.get(f'/api/turns/{session}/log')).text()
        self.assertIn('designated 40 tiles', log)
        self.assertIn('=== exit 0 ===', log)
        self.assertEqual(server.game.turns, 0, 'the fortress was never released')

        # THE PIN, as the turn itself saw it. It names the fortress the record
        # is filed under and the session that record belongs to, which is the
        # whole of what `play` and every gated verb inside the turn resolve
        # through (EXECUTIVE-CORE.md 11.6).
        seen = (self.directory / 'pin-seen').read_text()
        self.assertIn(f'key={self.key}', seen)
        self.assertIn(f'session={session}', seen)
        # ...and it is gone now. A pin that outlives its turn refuses every
        # gated verb on a fortress nothing is wrong with. Polled, because
        # turn_finished() is the last thing run_turn() does and the record this
        # test waited for is written just before it.
        for _ in range(100):
            if not server.pin_path().exists():
                break
            await asyncio.sleep(0.05)
        self.assertFalse(server.pin_path().exists(), 'the turn left its pin behind')

    async def test_a_pin_that_came_back_from_a_backup_is_cleared_at_boot(self):
        """Every healthy snapshot contains one, and it must not survive the restore.

        save_after_turn() runs while the turn is still held, so the pin is on
        disk in EVERY post-turn backup -- this is the normal contents of a good
        archive, not the residue of a crash. Restore one into a fresh container
        and the harness starts life believing a turn owns a fortress; nothing
        would ever clear it, and every gated verb would refuse for the life of
        the container. Driven through restore_game(), the real boot path.
        """
        server.write_pin('9-9-9', 'a-turn-that-ended-in-another-container')
        with mock.patch.object(server.saves, 'restore', mock.AsyncMock(return_value=None)):
            await server.restore_game()
        self.assertFalse(server.pin_path().exists(),
                         'a restored pin outlived the container that wrote it')

    async def test_a_backup_from_before_graphics_does_not_turn_them_off(self):
        """prefs/ is in every snapshot, and every one older than HEWN says ASCII.

        The restore is stubbed; what it leaves on disk is not. The rest of the
        file must come through untouched -- it is the player's, not the image's.
        """
        prefs = self.directory / 'prefs'
        prefs.mkdir()
        (prefs / 'init.txt').write_text('[SOUND:NO]\n[USE_CLASSIC_ASCII:YES]\n[FPS:NO]\n')
        with mock.patch.object(server.saves, 'ROOT', self.directory), \
             mock.patch.object(server.saves, 'restore', mock.AsyncMock(return_value=None)):
            await server.restore_game()
        self.assertEqual((prefs / 'init.txt').read_text(),
                         '[SOUND:NO]\n[USE_CLASSIC_ASCII:NO]\n[FPS:NO]\n')

    async def test_the_turn_list_says_why_it_is_empty_with_no_fortress(self):
        self.probe.return_value = {**self.probe.return_value, 'identity': None}
        listed = await (await self.client.get('/api/turns')).json()
        self.assertEqual(listed['turns'], [])
        self.assertIn('No fortress is loaded', listed['reason'])

    async def test_a_turn_with_no_fortress_is_refused_and_claims_nothing(self):
        self.probe.return_value = {**self.probe.return_value, 'identity': None}
        response = await self.client.post('/api/turn', json={'instruction': 'dig'})
        self.assertEqual(response.status, 409)
        self.assertIn('No fortress is loaded', await response.text())
        self.assertEqual(server.game.turns, 0, 'a refused turn kept the claim')
        self.assertFalse((self.directory / 'forts').exists(),
                         'a refused turn made a directory to file itself under')

    async def test_a_turn_arriving_during_the_save_is_told_a_turn_is_running(self):
        """The ordering the claim exists to protect, from outside.

        A turn ends by saving, and for the length of that save the phase is not
        'playing' while the turn is still held. `identify()` answers None for
        any phase but 'playing', so asking WHICH fortress before claiming would
        answer this request with "no fortress is loaded, open one from the title
        screen" -- about a fortress that is loaded, during a turn that is
        plainly running. That is the exact misdirection turn_started() orders
        its own two checks to avoid, and it is invisible from inside
        turn_started() because the ordering under test is start_turn's.
        """
        server.game.phase = 'saving'
        server.game.turns = 1
        response = await self.client.post('/api/turn', json={'instruction': 'dig'})
        self.assertEqual(response.status, 409)
        text = await response.text()
        self.assertEqual(text, 'A turn is already running.')
        self.assertNotIn('fortress', text.lower())

    # -- the transcript: what the agent did, as opposed to what it printed ----

    def a_turn_record(self, session):
        server.write_record(self.key, {'session': session, 'instruction': 'dig',
                                       'exit': None, 'started': '', 'finished': None,
                                       'report': '', 'save': None})

    def a_session_file(self, session, body):
        """Named the way pi 0.85.1 names it: `<stamp>_<session-id>.jsonl`.

        Written as text and not as a list of dicts, because half of what this is
        testing is that a HALF-WRITTEN last line -- which is what a live session
        file has, every time it is read -- does not take the rest of the pane
        down with it.
        """
        directory = server.sessions_dir(self.key)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f'2026-09-10T06-39-42-581Z_{session}.jsonl'
        path.write_text(body)
        return path

    async def test_the_transcript_is_the_agents_steps_not_the_turns_output(self):
        session = 't-steps'
        self.a_turn_record(session)
        self.a_session_file(session, ''.join(line + '\n' for line in [
            json.dumps({'type': 'session', 'id': session}),
            json.dumps({'message': {'role': 'user', 'content': [
                {'type': 'text', 'text': 'WHAT CAME BEFORE. ' + 'x' * 5000}]}}),
            json.dumps({'message': {'role': 'assistant', 'content': [
                # `thinking`, the key pi 0.85.1 really writes. This line said
                # `text` once; the test passed and the pane showed nothing.
                {'type': 'thinking', 'thinking': 'where is the stone'},
                {'type': 'toolCall', 'name': 'bash',
                 'arguments': {'command': 'dfk look'}}]}}),
            json.dumps({'message': {'role': 'toolResult', 'content': [
                {'type': 'text', 'text': 'DATE: 2nd Slate'}]}}),
            '{"message": {"role": "assist',      # a torn line, and NOT the last:
            json.dumps({'message': {'role': 'assistant', 'content': [
                {'type': 'text', 'text': 'designated 40 tiles'}]}}),
            '{"message": {"role": "assist',      # pi is still writing this one
        ]))
        response = await self.client.get(f'/api/turns/{session}/transcript')
        self.assertEqual(response.status, 200, await response.text())
        rows = (await response.json())['rows']
        self.assertEqual([row['kind'] for row in rows],
                         ['think', 'cmd', 'out', 'say'],
                         'the steps did not come back in order, or a torn '
                         'line took the ones after it down with it')
        self.assertEqual(rows[0]['text'], 'where is the stone')
        self.assertEqual(rows[1]['text'], 'dfk look')
        # The one user message is the carry-forward block plus the order, and the
        # order is already printed at the head of this turn. Five thousand
        # characters of it in the pane would bury every step below it.
        self.assertNotIn('WHAT CAME BEFORE', json.dumps(rows))

    async def test_a_turn_that_has_not_written_a_step_yet_is_not_an_error(self):
        """The first seconds of every turn, and the state this endpoint exists for.

        A 404 or a raised error here reads on the page as "the agent did
        nothing", which is exactly the lie the log pane was already telling.
        """
        self.a_turn_record('t-early')
        response = await self.client.get('/api/turns/t-early/transcript')
        self.assertEqual(response.status, 200, await response.text())
        answer = await response.json()
        self.assertEqual(answer['rows'], [])
        self.assertTrue(answer.get('reason'), 'an empty pane with no reason for being empty')

    async def test_another_turns_session_file_is_not_served_for_this_one(self):
        """The negative control on the suffix match.

        The id is the TAIL of the filename, so the lookup is a glob -- and a glob
        loose enough to find the file at all is loose enough to find the wrong
        one. A fortress has twenty of these in the directory at once.
        """
        self.a_turn_record('t-mine')
        self.a_session_file('t-theirs', json.dumps(
            {'message': {'role': 'assistant',
                         'content': [{'type': 'text', 'text': 'someone elses turn'}]}}) + '\n')
        answer = await (await self.client.get('/api/turns/t-mine/transcript')).json()
        self.assertEqual(answer['rows'], [], 'a different turn\'s steps were served as this one\'s')

    async def test_a_transcript_cannot_be_asked_for_by_path(self):
        """With a fortress loaded, for the same reason the log check is: at the
        title screen the handler 404s before it looks at the name at all."""
        response = await self.client.get('/api/turns/t404/transcript')
        self.assertEqual(response.status, 404, 'a well-formed id did not reach the lookup')
        self.assertIn('No such turn', await response.text())
        request = mock.Mock(match_info={'session': '../../etc/passwd'})
        with self.assertRaises(server.web.HTTPBadRequest):
            await server.turn_transcript(request)

    # -- the export: the same turn, whole ---------------------------------------

    async def test_the_export_is_the_whole_turn_where_the_pane_is_cut(self):
        """Every cut the pane makes, made here and shown NOT to be made there.

        The row limit and the character cap are checked on the pane too, each
        placed so the other cannot be what hid it: the long output is the LAST
        row, inside the pane's window, so only the cap can cut its tail. That the
        pane drops the prompt is the first transcript test's job, not this one's.
        """
        session = 't-whole'
        self.a_turn_record(session)
        long_output = 'DATE: 2nd Slate\n' + 'y' * 3000 + '\nTHE LAST LINE OF OUTPUT'
        steps = [json.dumps({'message': {'role': 'assistant', 'content': [
                     {'type': 'toolCall', 'name': 'bash',
                      'arguments': {'command': f'dfk step {n}'}}]}})
                 for n in range(server.TRANSCRIPT_ROWS + 10)]
        self.a_session_file(session, ''.join(line + '\n' for line in [
            json.dumps({'type': 'session', 'id': session}),
            # A string and not a list: pi writes either, and the prompt is the
            # one row the pane never had to read.
            json.dumps({'message': {'role': 'user',
                                    'content': 'WHAT CAME BEFORE. ' + 'x' * 5000 + ' dig a hall'}}),
            *steps,
            json.dumps({'message': {'role': 'toolResult', 'content': [
                {'type': 'text', 'text': long_output}]}}),
            '{"message": {"role": "assist',
        ]))

        response = await self.client.get(f'/api/turns/{session}/transcript.txt')
        self.assertEqual(response.status, 200, await response.text())
        self.assertTrue(response.content_type.startswith('text/plain'))
        self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
        text = await response.text()
        self.assertIn('WHAT CAME BEFORE. ' + 'x' * 5000 + ' dig a hall', text,
                      'the prompt the agent was given is missing from the export, or cut')
        self.assertIn(long_output, text, 'a long tool output was cut in the export')
        self.assertIn('$ dfk step 0\n', text, 'the earliest steps were dropped from the export')
        self.assertIn(f'$ dfk step {server.TRANSCRIPT_ROWS + 9}\n', text)
        self.assertLess(text.index('WHAT CAME BEFORE'), text.index('$ dfk step 0\n'))
        self.assertLess(text.index('$ dfk step 0\n'), text.index(long_output))

        pane = json.dumps((await (await self.client.get(
            f'/api/turns/{session}/transcript')).json())['rows'])
        self.assertIn('DATE: 2nd Slate', pane, 'the long output fell out of the pane\'s window, '
                                               'so the cap below proves nothing')
        self.assertNotIn('y' * 3000, pane, 'the pane no longer caps a long output')
        self.assertNotIn('"dfk step 0"', pane, 'the pane no longer keeps only the last rows')

    async def test_an_export_with_no_file_says_why(self):
        """404 and not an empty 200: a blank page saved for analysis reads as a
        turn in which nothing happened. Pruning is named because it is the usual
        reason, and the one a person cannot see from the page."""
        self.a_turn_record('t-pruned')
        response = await self.client.get('/api/turns/t-pruned/transcript.txt')
        self.assertEqual(response.status, 404)
        self.assertIn('pruned', await response.text())

    async def test_the_export_keeps_the_transcripts_guards(self):
        response = await self.client.get('/api/turns/t404/transcript.txt')
        self.assertEqual(response.status, 404, 'a well-formed id did not reach the lookup')
        self.assertIn('No such turn', await response.text())
        request = mock.Mock(match_info={'session': '../../etc/passwd'})
        with self.assertRaises(server.web.HTTPBadRequest):
            await server.turn_transcript_text(request)
        self.a_turn_record('t-mine')
        self.a_session_file('t-theirs', json.dumps(
            {'message': {'role': 'assistant',
                         'content': [{'type': 'text', 'text': 'someone elses turn'}]}}) + '\n')
        response = await self.client.get('/api/turns/t-mine/transcript.txt')
        self.assertNotIn('someone elses turn', await response.text(),
                         'a different turn\'s steps were exported as this one\'s')

    async def test_a_turn_log_cannot_be_asked_for_by_path(self):
        """With a fortress, and that is the point.

        At the title screen this check passes for every session id there is,
        well-formed or not, because the handler 404s before it ever looks at the
        name -- a check that cannot fail. So: a fortress is loaded, a well-formed
        id that names nothing gets an honest 404, and only then does the
        traversal get refused.
        """
        response = await self.client.get('/api/turns/t404/log')
        self.assertEqual(response.status, 404, 'a well-formed id did not reach the lookup')
        self.assertIn('No log for that turn', await response.text())
        # An HTTP client resolves `..` out of a path before it sends it, so the
        # traversal is put to the handler the way a hand-written request puts
        # it: as the session id itself.
        request = mock.Mock(match_info={'session': '../../etc/passwd'})
        with self.assertRaises(server.web.HTTPBadRequest):
            await server.turn_log(request)


class TimeRequests(unittest.TestCase):
    def test_progress_updates_and_matching_cleanup(self):
        requests = server.TimeRequest()
        first = requests.put('run-1', 3, 100, 700, 'paused')
        self.assertEqual(first['currentTick'], 700)
        self.assertEqual(requests.status()['state'], 'paused')
        requests.put('run-1', 3, 100, 1300, 'running')
        self.assertFalse(requests.drop('an-older-command'))
        self.assertEqual(requests.status()['currentTick'], 1300)
        self.assertTrue(requests.drop('run-1'))
        self.assertIsNone(requests.status())

    def test_a_second_request_cannot_replace_the_first(self):
        requests = server.TimeRequest()
        requests.put('run-1', 1, 0, 0, 'waiting')
        with self.assertRaises(server.web.HTTPConflict):
            requests.put('run-2', 1, 0, 0, 'waiting')


class WhichFortress(unittest.IsolatedAsyncioTestCase):
    """`identify()` is what lets the UI name the fortress and, from step 5, what
    the turn pins itself to. Every one of these is a way for it to lie."""

    def setUp(self):
        self.game = a_playing_game()
        self.game.IDENTITY_TTL = 0  # no cache: each test asks a fresh question

    def probe(self, **kwargs):
        state = {'map': True, 'fort': True, 'paused': True, 'request': False,
                 'timer': 0, 'stage': 0, 'identity': None}
        state.update(kwargs)
        return mock.patch.object(server.dfhack, 'probe',
                                 mock.AsyncMock(return_value=state))

    async def test_a_loaded_fortress_is_named_in_status(self):
        who = {'id1': 1, 'id2': 2, 'site': 7, 'name': 'Boatmurdered', 'world': 'Osaorid'}
        with self.probe(identity=who):
            await self.game.identify()
        self.assertEqual(self.game.status()['fortress'], who)
        self.assertIsNone(self.game.status()['fortressError'])

    async def test_the_title_screen_is_not_an_error(self):
        """No fortress and a broken bridge must not render the same. The UI
        tells the player to pick a save in one case and to worry in the other."""
        with self.probe(map=False, fort=False, identity=None):
            await self.game.identify()
        self.assertIsNone(self.game.status()['fortress'])
        self.assertIsNone(self.game.status()['fortressError'])

    async def test_a_failed_probe_clears_the_name_it_cannot_confirm(self):
        """The one that matters. A name that outlives the fortress it named is
        the lying instrument this whole change exists to remove: the player
        switches, DFHack goes unreachable for a poll, and the header keeps
        flying the old fortress's name over a game that is not it."""
        with self.probe(identity={'id1': 1, 'id2': 2, 'site': 7,
                                  'name': 'Boatmurdered', 'world': 'Osaorid'}):
            await self.game.identify()
        self.assertEqual(self.game.status()['fortress']['name'], 'Boatmurdered')
        with mock.patch.object(server.dfhack, 'probe',
                               mock.AsyncMock(side_effect=server.dfhack.DFHackError('no socket'))):
            await self.game.identify()
        self.assertIsNone(self.game.status()['fortress'])
        self.assertIn('no socket', self.game.status()['fortressError'])

    async def test_a_game_that_is_not_running_is_never_probed(self):
        """`identify()` is called on every status poll, and status is what a
        parked container is diagnosed with. Waking DF to answer it would make
        the diagnostic the cause of the thing it diagnoses."""
        self.game.phase = 'parked'
        asked = mock.AsyncMock(return_value={'map': True, 'fort': True, 'identity': {}})
        with mock.patch.object(server.dfhack, 'probe', asked):
            await self.game.identify()
        asked.assert_not_awaited()
        self.assertIsNone(self.game.status()['fortress'])

    async def test_the_answer_is_cached_between_polls(self):
        """Status is polled every couple of seconds by every open tab. One
        subprocess per tab per poll is a cost nobody would choose deliberately."""
        self.game.IDENTITY_TTL = 60
        asked = mock.AsyncMock(return_value={'map': True, 'fort': True, 'identity': None})
        with mock.patch.object(server.dfhack, 'probe', asked):
            await self.game.identify()
            await self.game.identify()
            await self.game.identify()
        self.assertEqual(asked.await_count, 1)


class Retirement(unittest.IsolatedAsyncioTestCase):
    """A fortress's story ending is a harness state, and the harness must be
    able to say so without deleting the fortress (EXECUTIVE-CORE.md 11.7).

    The three states are kept apart for the same reason the identity's are: a
    container on the title screen has no fortress to be asked about, and
    answering "not retired" there is an answer about nothing.
    """

    def setUp(self):
        self.directory = pathlib.Path(tempfile.mkdtemp())
        self.harness = mock.patch.object(server, 'HARNESS', self.directory)
        self.harness.start()
        self.addCleanup(self.harness.stop)
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.game = a_playing_game()
        self.game.IDENTITY_TTL = 0
        # The MODULE's game, not just a local one: the boot test below drives
        # the real restore_game(), which reaches for `server.game` by name. Left
        # unpatched it sets the phase on the object every other test in this
        # file shares, and the damage lands somewhere else entirely.
        self.patched_game = mock.patch.object(server, 'game', self.game)
        self.patched_game.start()
        self.addCleanup(self.patched_game.stop)
        self.who = {'id1': 1, 'id2': 2, 'site': 3, 'name': 'Boatmurdered',
                    'world': 'Osaorid'}
        self.game.fortress = self.who
        self.marker = self.directory / 'forts' / '1-2-3' / 'retired'
        self.marker.parent.mkdir(parents=True)

    def test_a_loaded_fortress_with_no_marker_is_running_not_unknown(self):
        self.assertIs(self.game.status()['retired'], False)

    def test_with_no_fortress_there_is_nothing_to_answer_about(self):
        self.game.fortress = None
        self.assertIsNone(self.game.status()['retired'])

    def test_the_marker_is_read_back_field_by_field(self):
        self.marker.write_text('retired=2026-09-10T00:00:00Z\n'
                               'game_date=12th Granite, 253\n'
                               'final_population=0 dwarves\n'
                               'note=the last one starved\n')
        self.assertEqual(self.game.status()['retired'], {
            'retired': '2026-09-10T00:00:00Z',
            'game_date': '12th Granite, 253',
            'final_population': '0 dwarves',
            'note': 'the last one starved'})

    async def test_the_marker_survives_the_boot_that_clears_the_pin(self):
        """THE discriminating one, and it is a test about a neighbour.

        Both files live at the harness root's fortress directories and both are
        written by the harness rather than by DF, so the obvious next change to
        the boot path -- "clear the stale harness state" -- takes the marker with
        the pin. It must not: the pin is a claim that expires with a process, the
        marker is a record, and C6 says records are kept and never deleted. A
        retired fortress that comes back from R2 as active is the harness
        forgetting a thing the player told it.
        """
        self.marker.write_text('retired=2026-09-10T00:00:00Z\n')
        server.write_pin('1-2-3', 'a-turn-from-the-container-that-died')
        with mock.patch.object(server.saves, 'restore', mock.AsyncMock(return_value=None)):
            await server.restore_game()
        self.assertFalse(server.pin_path().exists(), 'the pin outlived the boot')
        self.assertTrue(self.marker.exists(),
                        'the boot deleted a record, which is the one thing it must not do')


if __name__ == '__main__':
    unittest.main(verbosity=2)
