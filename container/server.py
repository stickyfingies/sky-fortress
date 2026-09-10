import asyncio
import ctypes
from contextlib import suppress
import grp
import os
from pathlib import Path
import re

from aiohttp import web, WSMsgType
import dfhack
import saves

# Nothing on disk that R2 does not already have: stopping loses no progress.
STOPPABLE = {'ready', 'backed-up', 'parked', 'restore-failed'}
# Disk holds progress R2 lacks. Stopping loses it, so hold the container up --
# but the Worker bounds how long, because an unbounded hold is an unbounded bill.
HOLDING = {'backup-failed', 'crashed'}
# The agent's key, and where it has to end up.
#
# The platform hands secrets to the container as environment variables, which
# means they arrive on THIS process. The agent runs as a different user and
# cannot read this process's environment, so the key is written once to a file
# that user can read -- and then removed from os.environ, because everything DF
# and the agent are launched with inherits from here, and a key in the game's
# environment is a key in every crash dump and every `ps e`.
#
# What this does not do: hide the key from the agent. It has arbitrary code
# execution inside DF via `dfhack-run lua`, and DF runs as a user in the same
# group. See EXECUTIVE-CORE.md 2.4.
KEYFILE = Path(os.environ.get('OPENROUTER_KEYFILE', '/run/harness/openrouter.key'))
# How long after the last viewer leaves before saving and parking the fortress.
# A closed tab, a suspended laptop and a dropped connection look identical at
# the socket, so give a real person time to come back before acting.
PARK_GRACE = float(os.environ.get('PARK_GRACE', 600))


class Game:
    def __init__(self):
        self.process = None
        self.phase = 'restoring'
        self.last_backup = None
        self.last_origin = None
        self.error = None
        self.lock = asyncio.Lock()
        self.watcher = None
        self.viewers = 0
        self.park_task = None
        self.parking = False
        self.turns = 0

    def status(self):
        return {'phase': self.phase, 'lastBackup': self.last_backup,
                'lastOrigin': self.last_origin, 'error': self.error,
                'viewers': self.viewers,
                'turns': self.turns,
                # A turn in flight is never safe to stop, whatever the phase
                # says. In practice a turn implies 'playing', which is not in
                # STOPPABLE anyway; this is here so that stays true if the phase
                # moves under it.
                'safeToStop': self.phase in STOPPABLE and not self.turns,
                'holdingUnsavedWork': self.phase in HOLDING}

    async def start(self):
        async with self.lock:
            if self.phase not in ('ready', 'backed-up', 'parked'):
                raise web.HTTPConflict(text='Game is running or saves need attention.')
            self.parking = False
            self.process = await asyncio.create_subprocess_exec('./dwarfort', cwd=saves.ROOT)
            self.phase = 'playing'
            self.error = None
            self.watcher = asyncio.create_task(self.watch())
            await focus_game()

    async def watch(self):
        code = await self.process.wait()
        if self.parking:
            return  # park() killed DF on purpose and owns the phase from here
        async with self.lock:
            self.cancel_park()
            if code != 0:
                self.phase = 'crashed'
                self.error = (f'DF exited with code {code}. Previous R2 backup is unchanged; '
                              'you can still back up the save files on disk.')
                return
            await self.backup()

    async def backup(self, origin='clean-exit'):
        self.phase = 'backing-up'
        try:
            manifest = await saves.backup(origin)
            self.last_backup, self.last_origin = manifest['created'], manifest['origin']
            self.phase = 'backed-up'
            self.error = None
        except saves.NoSaveData as error:
            # Nothing was ever saved, so there is nothing to preserve and no
            # reason to alarm anyone -- but do not claim a backup happened.
            self.phase = 'ready'
            self.error = str(error)
            print('Nothing to back up:', error, flush=True)
        except Exception as error:
            self.phase = 'backup-failed'
            self.error = str(error)
            print('Backup failed:', error, flush=True)

    async def save_and_back_up(self):
        """Ask DF for a real save and upload it. True if the snapshot landed.

        Callers own the phase afterwards: a snapshot does not make a *running*
        game safe to stop, because progress since the save is not in R2.
        """
        await dfhack.save_now()
        await self.backup(origin='quicksave')
        return self.phase == 'backed-up'

    # -- viewer tracking -------------------------------------------------
    # All signed-in tabs share one game, so count sockets rather than tracking
    # a single "connected" flag: a second tab closing must not park the fort.

    def viewer_joined(self):
        self.viewers += 1
        self.cancel_park()

    def viewer_left(self):
        self.viewers = max(0, self.viewers - 1)
        self.maybe_park()

    # -- turn tracking ---------------------------------------------------
    # An agent turn is a second reason to keep the container alive, and it is
    # invisible to viewer counting. Without this, a player can close the last tab
    # while a turn is still designating, and PARK_GRACE later the container saves
    # and shuts down underneath it -- the container-native form of the problem
    # that KillMode=process solves at /opt, where a service restart killed a
    # running turn. See EXECUTIVE-CORE.md 7.1.
    #
    # A counter symmetric with the viewer count, not a longer grace period: a
    # turn's length is not known in advance, so there is no grace long enough.

    async def turn_started(self):
        """Claim the fortress for a turn, or refuse.

        Async, and under the same lock park() uses, because the two decisions
        have to be made against the same instant: without it a turn can be
        admitted while park() is already killing DF, and the turn then runs
        against a fortress that is not there. This is also the check-and-spawn
        discipline the /command endpoint at /opt needed -- the check and the
        claim must be inseparable, or two requests a moment apart both pass it.

        Deliberately does NOT cancel a pending park. park() re-reads this counter
        under the lock and stands down on its own, so there is exactly one place
        that decides whether a park proceeds. Two mechanisms racing to prevent
        the same thing means neither is really the one being tested.
        """
        async with self.lock:
            if self.phase != 'playing':
                raise web.HTTPConflict(text='No game is running.')
            self.turns += 1

    async def turn_finished(self):
        async with self.lock:
            self.turns = max(0, self.turns - 1)
            self.maybe_park()

    def maybe_park(self):
        """Start the countdown if nothing is left holding the fortress open."""
        if (not self.viewers and not self.turns
                and self.phase == 'playing' and self.park_task is None):
            self.park_task = asyncio.create_task(self.park())

    def cancel_park(self):
        if self.park_task:
            self.park_task.cancel()
            self.park_task = None

    async def park(self):
        """Nobody is watching: save the fortress for real, back it up, shut down."""
        await asyncio.sleep(PARK_GRACE)  # a returning viewer cancels the task here
        async with self.lock:
            # This is THE decision about whether a park proceeds. A turn that
            # claimed the fortress during the grace period is counted here and
            # nowhere else -- turn_started() does not cancel this task, it just
            # raises the count and lets this check stand the park down.
            if self.viewers or self.turns or self.phase != 'playing':
                self.park_task = None
                return
            try:
                self.phase = 'saving'
                state = await dfhack.wait_ready()
                if state['map'] and state['fort']:
                    if not await self.save_and_back_up():
                        self.park_task = None
                        return  # backup() recorded the failure; leave DF alone
                else:
                    # DF is sitting on the title screen with no fortress loaded.
                    # There is nothing to save and nothing to lose, so park it
                    # rather than bill for an idle menu until the hold expires.
                    print('Parking DF at the title screen; no fortress to save.', flush=True)
            except Exception as error:
                # Never kill DF over a save we could not confirm. Holding the
                # container costs money; killing it costs the fortress.
                self.phase = 'playing'
                self.error = f'Unattended save failed, game left running: {error}'
                print('Park save failed:', error, flush=True)
                self.park_task = None
                return
            self.parking = True
            self.process.kill()
            await self.process.wait()
            self.phase = 'parked'
            self.error = None  # a park that succeeded clears an earlier failure
            self.park_task = None


game = Game()


async def focus_game():
    # There is no desktop/window manager in this image to grant SDL input focus.
    # Wait for DF's X window, then explicitly focus it on every launch.
    for _ in range(100):
        query = await asyncio.create_subprocess_exec('xwininfo', '-root', '-tree', stdout=asyncio.subprocess.PIPE)
        output, _ = await query.communicate()
        match = re.search(rb'(0x[0-9a-f]+) "Dwarf Fortress"', output)
        if match:
            xlib = ctypes.CDLL('libX11.so.6')
            xlib.XOpenDisplay.restype = ctypes.c_void_p
            xlib.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
            display = xlib.XOpenDisplay(None)
            if not display:
                raise RuntimeError('Unable to open game display')
            xlib.XSetInputFocus(display, int(match[1], 16), 2, 0)
            xlib.XCloseDisplay(display)
            return
        await asyncio.sleep(0.1)
    raise RuntimeError('DF window did not appear')


async def status(request):
    return web.json_response(game.status(), headers={'Cache-Control': 'no-store'})


async def start(request):
    await game.start()
    return web.json_response(game.status())


async def retry_backup(request):
    async with game.lock:
        # A crash leaves save files on disk that R2 does not have. They are just
        # as uploadable as any other save, so let the player recover them
        # instead of reserving crash recovery for an operator.
        if game.phase not in ('backup-failed', 'crashed'):
            raise web.HTTPConflict(text='No pending backup to retry.')
        await game.backup(origin='crash-recovery' if game.phase == 'crashed' else 'clean-exit')
    return web.json_response(game.status())


async def save_game(request):
    """Save and upload without leaving the game -- the payoff of having DFHack."""
    async with game.lock:
        if game.phase != 'playing':
            raise web.HTTPConflict(text='No game is running.')
        try:
            game.phase = 'saving'
            if await game.save_and_back_up():
                # Still playing: the game is live, so the container must not be
                # treated as idle-stoppable just because a snapshot exists.
                game.phase = 'playing'
        except Exception as error:
            # Any escape leaves the phase stuck on 'saving', which is neither
            # stoppable nor holding, so the container would idle on forever.
            game.phase = 'playing'
            game.error = str(error)
            raise web.HTTPConflict(text=str(error))
    return web.json_response(game.status())


async def websocket(request):
    ws = web.WebSocketResponse(protocols=('binary',), max_msg_size=1024 * 1024, heartbeat=30)
    # Prepare before dialling x11vnc, so a refused connection cannot leak a socket.
    await ws.prepare(request)
    reader, writer = await asyncio.open_connection('127.0.0.1', 5900)

    async def to_browser():
        try:
            while data := await reader.read(65536):
                await ws.send_bytes(data)
        finally:
            await ws.close()

    sender = asyncio.create_task(to_browser())
    game.viewer_joined()
    try:
        async for message in ws:
            if message.type == WSMsgType.BINARY:
                writer.write(message.data)
                await writer.drain()
            elif message.type == WSMsgType.ERROR:
                break
    finally:
        game.viewer_left()
        sender.cancel()
        with suppress(asyncio.CancelledError, ConnectionError):
            await sender
        writer.close()
        await writer.wait_closed()
    return ws


async def home(request):
    return web.FileResponse('/app/index.html', headers={'Cache-Control': 'no-store'})


def place_api_key():
    """Move OPENROUTER_API_KEY out of this process's environment and into a
    file the agent's user can read. Returns whether a key was found."""
    key = os.environ.pop('OPENROUTER_API_KEY', None)
    if not key:
        print('No OPENROUTER_API_KEY; turns will refuse to run.', flush=True)
        return False
    KEYFILE.parent.mkdir(parents=True, exist_ok=True)
    # 0o640 and the group the agent is in: readable by the agent, by nobody
    # else. Written before the mode is set would leave a window at 0o644.
    handle = os.open(KEYFILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(handle, 'w') as out:
        out.write(key)
    try:
        os.chown(KEYFILE, -1, grp.getgrnam('harness').gr_gid)
    except KeyError:
        # A checkout rather than the image. One principal, so 0o640 owned by
        # this user is already exactly right.
        pass
    return True


async def launch(app):
    # Both principals write under the harness directory, which is setgid to the
    # group they share. setgid fixes the GROUP and not the MODE, so without this
    # DF's Lua writes the anchor 0o644 and the agent cannot update it.
    os.umask(0o002)
    place_api_key()
    children = []
    children.append(await asyncio.create_subprocess_exec('Xvfb', ':99', '-screen', '0', '1280x800x24', '-nolisten', 'tcp'))
    for _ in range(100):
        if Path('/tmp/.X11-unix/X99').exists():
            break
        await asyncio.sleep(0.1)
    else:
        raise RuntimeError('Display failed to start')
    # Latency flags, all measured against a full-screen repaint (a camera pan):
    # -nonap stops x11vnc lengthening its poll interval when the screen has been
    # quiet, which is exactly when the next keystroke arrives; -threads stops
    # input waiting behind the polling loop; -defer/-wait cut the deliberate
    # 20ms+20ms hold before an update is sent. Together: 263ms -> 86ms.
    # -noxdamage stays: it is not what was costing the time, and SDL under Xvfb
    # cannot be trusted to report damage reliably.
    children.append(await asyncio.create_subprocess_exec(
        'x11vnc', '-display', ':99', '-localhost', '-rfbport', '5900',
        '-forever', '-shared', '-nopw', '-xkb', '-noxdamage', '-quiet',
        '-nonap', '-threads', '-defer', '5', '-wait', '5'))
    async def restore_game():
        try:
            manifest = await saves.restore()
            if manifest:
                game.last_backup, game.last_origin = manifest['created'], manifest['origin']
            game.phase = 'ready'
        except Exception as error:
            game.phase = 'restore-failed'
            game.error = str(error)
            print('Restore failed; refusing to start DF:', error, flush=True)
    restore_task = asyncio.create_task(restore_game())
    yield
    restore_task.cancel()
    with suppress(asyncio.CancelledError):
        await restore_task
    game.cancel_park()
    if game.process and game.process.returncode is None:
        # Shutdown/crash cannot safely manufacture an in-game save.
        # Never replace a good R2 snapshot with a forced-shutdown snapshot.
        game.process.kill()
        await game.process.wait()
    if game.watcher:
        with suppress(asyncio.CancelledError):
            await game.watcher
    for child in children:
        if child.returncode is None:
            child.terminate()
            await child.wait()


app = web.Application(client_max_size=4096)
app.cleanup_ctx.append(launch)
app.add_routes([web.get('/', home), web.get('/api/status', status),
                web.post('/api/start', start), web.post('/api/backup', retry_backup),
                web.post('/api/save', save_game), web.get('/websockify', websocket)])
app.router.add_static('/novnc/', '/usr/share/novnc', show_index=False)
app.router.add_static('/assets/', '/app/assets', show_index=False)
# Guarded so the module can be imported by a test. Everything above is
# declarative; nothing starts until this runs.
if __name__ == '__main__':
    web.run_app(app, host='0.0.0.0', port=8080, shutdown_timeout=30)
