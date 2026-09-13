import asyncio
import collections
import ctypes
from contextlib import suppress
from datetime import datetime, timezone
import grp
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time

from aiohttp import web, WSMsgType
import dfhack
import diagnostics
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
# What this does NOT do is hide the key from the agent: it has arbitrary code
# execution inside DF via `dfhack-run lua`, and DF runs as a user in the same
# group. So deployed, this file does not hold a key at all -- the Worker is the
# container's only route to OpenRouter and attaches the real credential on the
# way out, and what arrives here is a placeholder. Reading it gets you nothing.
# A local checkout has ordinary internet and no Worker, so there the file holds
# the real thing and the paragraph above is the whole protection.
# See EXECUTIVE-CORE.md 2.4 and 10.5.
#
# NOT under /run. `/run` is a fresh tmpfs in the deployed runtime, so the
# directory the Dockerfile creates there at BUILD time does not exist at RUN
# time and the game's user cannot create it -- which took the whole service
# down the first time a key existed to place. The build-time filesystem is not
# the runtime filesystem, and the difference is invisible locally, where the
# image's own /run is what you get. NOT under harness/ either: that directory
# rides into every R2 snapshot, and a key in a backup is a key in a backup.
KEYFILE = Path(os.environ.get('OPENROUTER_KEYFILE', '/opt/df/secrets/openrouter.key'))
# One turn of the agent, and where its record goes.
#
# The record is written HERE and not by the turn script, because the turn script
# cannot report its own exit status: a turn that dies has nothing left to write
# with. Both files live under the harness directory, which is in SAVE_DIRS, so a
# fortress that comes back from R2 brings its recent turns with it -- which is
# also what a fresh turn carries forward (EXECUTIVE-CORE.md 8.3).
PLAY = os.environ.get('PLAY_BIN', '/app/dfkit/play')
# HOW A TURN IS STOPPED, and why it is a separate program run as a different
# user. The server is `dwarf` and the turn's processes are `agent`, so this
# process cannot signal its own turn's process group: killpg checks permission
# per member and returns EPERM. `dfkit/stop` is the one line of privilege that
# closes that gap, reached through a NOPASSWD sudoers rule that permits exactly
# it. The whole argument, and the two stops that do NOT work, are in that file.
#
# Overridable for the same reason PLAY_BIN is: the unit tests run the server and
# a fake turn as ONE user, where the privilege boundary this exists to cross does
# not exist. That is a real limit of those tests and not a thing to paper over --
# the sudo hop is asserted in test_agent.py, which runs as root in the image and
# can be both users. See EXECUTIVE-CORE.md.
STOP = shlex.split(os.environ.get('STOP_BIN', 'sudo -u agent /app/dfkit/stop'))
HARNESS = Path(os.environ.get('DFK_HARNESS', str(saves.ROOT / saves.HARNESS)))


def fort_key(identity):
    """The name a fortress's directory is filed under, or None.

    Must agree character for character with `util.site_key()` and with the key
    `dfkit/sitecheck` prints, because a turn's record is written by THIS process
    and read by `play` running as another user (EXECUTIVE-CORE.md 11.6).
    """
    if not identity:
        return None
    return f'{identity["id1"]}-{identity["id2"]}-{identity["site"]}'


def turns_dir(key):
    return HARNESS / 'forts' / key / 'turns'


def sessions_dir(key):
    return HARNESS / 'forts' / key / 'sessions'


# HOW MUCH OF THE AGENT'S OWN ACCOUNT SURVIVES TO THE PAGE.
#
# A turn is a few dozen steps and a tool result can be a whole `dfk look`, so
# both bounds are applied HERE and not in the browser: the pane is polled every
# three seconds for the whole length of a running turn, and shipping a megabyte
# of dumped struct each time to throw most of it away is a cost paid on the
# player's connection.
TRANSCRIPT_ROWS = 150
TRANSCRIPT_CHARS = {'cmd': 400, 'out': 700, 'say': 1500, 'think': 400}


def session_file(key, session):
    """The pi session file for one turn, or None if it has not appeared yet.

    pi 0.85.1 -- the version this image pins -- names it
    `<stamp>_<session-id>.jsonl` (`dist/core/session-manager.js`), so the id is
    the SUFFIX and not the whole name. Matching on `f'{session}.jsonl'` finds
    nothing and reads as "the agent has done nothing", which is the failure this
    endpoint exists to stop telling. The bare name is accepted too so that a pi
    that stops stamping degrades to a working pane rather than a silent one.
    """
    directory = sessions_dir(key)
    exact = directory / f'{session}.jsonl'
    if exact.is_file():
        return exact
    try:
        # `session` is already matched against [0-9A-Za-z_-] by the handler, so
        # there is nothing here for a glob metacharacter to do.
        matches = sorted(p for p in directory.glob(f'*_{session}.jsonl') if p.is_file())
    except OSError:
        return None
    return matches[-1] if matches else None


def read_transcript(path, full=False):
    """One turn's steps, as rows the page can render without knowing pi.

    Read whole on every poll rather than tailed. The file is one turn -- tens of
    kilobytes -- and a tail would have to find a line boundary in a file being
    appended to right now; the truncation above is what actually bounds the
    response.

    `full` is the export, and the opposite bargain: no caps, no row limit, and
    the user row KEPT. It is fetched once, on a click, by someone taking the
    whole turn somewhere else to study it -- and for that, the prompt the agent
    was given is half the evidence. The pane stays bounded because it is polled.

    The last line of a live session is regularly a partial write, so an
    unparsable line is skipped rather than treated as the end of the file.

    USER rows are dropped on purpose. There is exactly one -- pi is invoked with
    `-p`, one prompt per turn -- and it is the carry-forward block plus the
    order, hundreds of lines of it, whose only readable part is the instruction
    the page has already printed at the top of this very turn.
    """
    rows = []
    with path.open(encoding='utf-8', errors='replace') as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get('message', entry)
            if not isinstance(message, dict):
                continue
            role, content = message.get('role'), message.get('content')
            if role == 'user':
                if not full:
                    continue
                if isinstance(content, str):
                    content = [{'type': 'text', 'text': content}]
            if not isinstance(content, list):
                continue    # `session`, `model_change` and the rest carry no role
            for part in content:
                if not isinstance(part, dict):
                    continue
                kind, text = None, ''
                if part.get('type') == 'toolCall':
                    arguments = part.get('arguments')
                    arguments = arguments if isinstance(arguments, dict) else {}
                    # `bash` is the tool this agent runs on, so its command IS
                    # the step. report_harness_issue and anything added later
                    # have no command and fall back to their arguments, which is
                    # ugly and honest rather than blank.
                    kind = 'cmd'
                    text = arguments.get('command') or f'{part.get("name")} {json.dumps(arguments)}'
                elif part.get('type') == 'text':
                    kind = {'toolResult': 'out', 'user': 'user'}.get(role, 'say')
                    text = part.get('text') or ''
                elif part.get('type') == 'thinking':
                    # `thinking`, NOT `text`. Written from the shape pi actually
                    # emits: the first draft read `text` here, the synthetic test
                    # fixture agreed with it, and both were wrong -- every
                    # thinking block in every real session on the source box was
                    # silently dropped and the pane still looked plausible,
                    # because the tool calls were there. The `text` fallback is
                    # for a pi that renames it back.
                    kind = 'think'
                    text = part.get('thinking') or part.get('text') or ''
                if not kind or not str(text).strip():
                    continue
                text = str(text).strip()
                cap = None if full else TRANSCRIPT_CHARS[kind]
                if cap and len(text) > cap:
                    text = text[:cap] + '\n...'
                rows.append({'kind': kind, 'text': text})
    return rows if full else rows[-TRANSCRIPT_ROWS:]


def read_retirement(key):
    """What `forts/<key>/retired` says, `False` when there is no marker to read.

    Three states and they are kept apart on purpose, exactly as the identity is
    (EXECUTIVE-CORE.md 11.6): `None` from `status()` means there is no fortress
    to ask about, `False` means one is loaded and its story is still running,
    and a dict means it is over. Collapsing the first two would have the UI say
    "active" about a container sitting on the title screen.

    Retirement is a harness state, never a DF action, and the marker is the only
    record of it -- so this reads the file every call rather than caching. It is
    one small read against a directory that is already open for the turn.
    """
    if not key:
        return None
    try:
        text = (HARNESS / 'forts' / key / 'retired').read_text()
    except OSError:
        return False
    out = {}
    for line in text.splitlines():
        name, _, value = line.partition('=')
        if _:
            out[name.strip()] = value.strip()
    return out


# THE PIN: which fortress a running turn claimed.
#
# Step 4 gave every fortress its own directory, keyed by the identity the loaded
# game reports -- which had a cost nobody asked for. The wrong-fortress check
# used to compare a bound identity against the live one; now the directory is
# NAMED by the live one, so the two agree by construction and the check has
# become a checksum on a file. The pin is what gives it something real to
# compare against again: a name that does not move when the PLAYER moves
# (EXECUTIVE-CORE.md 11.5, 11.6).
#
# A function and not a module constant, for the same reason turns_dir() is one:
# HARNESS is what a test points somewhere else, and a constant computed at
# import would keep naming the real container's harness directory.
def pin_path():
    return HARNESS / '.pin'


def write_pin(key, session):
    """Claim the fortress for this turn, on disk, where the other users can see it.

    Read by `play` (as `agent`) and by every gated verb inside the turn (as
    `dwarf`, through util.read_pin) -- which is why it is a file at the shared
    root and not a variable in this process. The server's umask is 002, set in
    launch(), so what lands here is group-writable and both principals can read
    it.
    """
    path = pin_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'key={key}\nsession={session}\n'
                    f'started={datetime.now(timezone.utc).isoformat()}\n')


def clear_pin():
    pin_path().unlink(missing_ok=True)


def graphics_on():
    """Keep HEWN on after a restore brought the ASCII setting back.

    The image bakes HEWN in and sets USE_CLASSIC_ASCII:NO, but prefs/ rides in
    every snapshot, and every snapshot written before HEWN says YES. Restoring
    one quietly puts the fortress back in ASCII, and nothing would ever say
    so. Only that one token is touched: the rest of the file is the player's.
    Latin-1 so DF's CP437 bytes survive the round trip unchanged.
    """
    init = saves.ROOT / 'prefs' / 'init.txt'
    if not init.is_file():
        return
    text = init.read_text(encoding='latin-1')
    if '[USE_CLASSIC_ASCII:YES]' in text:
        init.write_text(text.replace('[USE_CLASSIC_ASCII:YES]', '[USE_CLASSIC_ASCII:NO]'),
                        encoding='latin-1')
        print('Restored prefs asked for classic ASCII; switched back to graphics.', flush=True)
# Keep the last N turn records. Same bound, same reason as the turn script's own
# housekeeping: everything here rides in every R2 snapshot.
KEEP_TURNS = 20
# How long after the last viewer leaves before saving and parking the fortress.
# A closed tab, a suspended laptop and a dropped connection look identical at
# the socket, so give a real person time to come back before acting.
PARK_GRACE = float(os.environ.get('PARK_GRACE', 600))


async def vnc_input(allowed):
    """Take the player's hands off the game, or give them back.

    x11vnc has a remote-control channel, and `-R viewonly` stops KeyEvent and
    PointerEvent from every connected client at once while framebuffer updates
    keep flowing. That is the whole lock: the player keeps watching, live, and
    cannot touch. It was worth proving rather than assuming, because the obvious
    alternative -- parsing the RFB client stream in the proxy below and dropping
    two message types -- is a message-boundary parser that has to stay correct
    against every extension noVNC negotiates. Spike: EXECUTIVE-CORE.md 10.9.

    Deliberately NOT the browser's `rfb.viewOnly`. The page sets that too, and
    should, because it is instant and it stops the cursor drawing; but a page is
    something a stale tab can be out of date about. Enforcement is here.
    """
    process = await asyncio.create_subprocess_exec(
        'x11vnc', '-display', ':99', '-R', 'noviewonly' if allowed else 'viewonly',
        env={**os.environ, 'DISPLAY': ':99'},
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await process.wait()
    if process.returncode != 0:
        raise RuntimeError('x11vnc would not change the input lock')


class Screen:
    """Who holds the cursor.

    THE SCREEN BELONGS TO WHOEVER IS AT IT, and until now that was enforced by
    refusing to let the agent near it at all (`dfk gui`, `dfk trade open`). This
    is the thing that replaces the refusal: one holder at a time, taken and
    dropped explicitly, and released when the turn ends whether or not the turn
    remembered to.

    The pause is part of the lock and not a separate courtesy. A menu sequence
    is a read-modify-write against a running simulation -- aim, then click, with
    DF redrawing in between -- so the agent stops the world for the length of
    it. That also makes the interruption honest: the player sees a frozen game
    and a banner saying who has it, rather than a cursor that fights theirs.

    What it restores on release is the pause state it FOUND, not `false`. A
    player who had paused to think keeps their pause.
    """

    def __init__(self):
        self.holder = None
        self.reason = ''
        self.since = None
        self.resume_running = False   # was time running when we took it?
        self.lock = asyncio.Lock()

    def status(self):
        return {'holder': self.holder, 'reason': self.reason, 'since': self.since}

    async def take(self, holder, reason):
        async with self.lock:
            if self.holder:
                raise web.HTTPConflict(
                    text=f'The screen is already held by {self.holder}: {self.reason}')
            # Pause FIRST, then lock input: the other order leaves a window in
            # which the player cannot act on a game that is still moving.
            self.resume_running = False
            with suppress(dfhack.DFHackError):
                state = await dfhack.probe()
                if state['map'] and not state['paused']:
                    await dfhack.run('lua', 'df.global.pause_state = true')
                    self.resume_running = True
            try:
                await vnc_input(False)
            except RuntimeError:
                if self.resume_running:
                    with suppress(dfhack.DFHackError):
                        await dfhack.run('lua', 'df.global.pause_state = false')
                    self.resume_running = False
                raise web.HTTPServiceUnavailable(text='The input lock did not take.')
            self.holder = holder
            self.reason = reason
            self.since = datetime.now(timezone.utc).isoformat()
            return self.status()

    async def drop(self):
        """Give the screen back. Safe to call when nobody holds it."""
        async with self.lock:
            if not self.holder:
                return False
            # Unlock input even if the unpause fails: a player locked out of
            # their own fortress is the worse of the two failures by a distance.
            with suppress(RuntimeError):
                await vnc_input(True)
            if self.resume_running:
                with suppress(dfhack.DFHackError):
                    await dfhack.run('lua', 'df.global.pause_state = false')
            self.holder = None
            self.reason = ''
            self.since = None
            self.resume_running = False
            return True


class TimeRequest:
    """A live `dfk run` request, shown to the player but never acted on here."""

    def __init__(self):
        self.current = None

    def status(self):
        return self.current

    def put(self, request_id, days, start, now, state):
        if self.current and self.current['id'] != request_id:
            raise web.HTTPConflict(text='Another request is already waiting for time.')
        if not self.current:
            self.current = {'id': request_id, 'days': days, 'startTick': start,
                            'since': datetime.now(timezone.utc).isoformat()}
        self.current.update({'currentTick': now, 'state': state})
        return self.current

    def drop(self, request_id=None):
        if self.current and (request_id is None or self.current['id'] == request_id):
            self.current = None
            return True
        return False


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
        # WHICH fortress is loaded, as of the last time we asked. Nothing in
        # this server ever loads one -- the player does, through DF's own title
        # screen -- so the only way to know is to look, and the only honest way
        # to report it is to say when we last looked (EXECUTIVE-CORE.md 11.2).
        self.fortress = None
        self.fortress_error = None
        self.fortress_at = 0.0

    IDENTITY_TTL = 5.0

    async def identify(self, force=False):
        """Refresh `self.fortress` from the game, at most every IDENTITY_TTL.

        Never raises: the status endpoint is what a stuck container is diagnosed
        WITH, so it must answer even when DFHack will not. A failure clears the
        identity rather than leaving the last one standing, because a name that
        outlives the fortress it named is worse than no name.
        """
        if self.phase != 'playing':
            self.fortress, self.fortress_error = None, None
            return self.fortress
        now = time.monotonic()
        if not force and now - self.fortress_at < self.IDENTITY_TTL:
            return self.fortress
        self.fortress_at = now
        try:
            state = await dfhack.probe()
        except (dfhack.DFHackError, OSError) as exc:
            self.fortress, self.fortress_error = None, str(exc)[:200]
            return self.fortress
        self.fortress = state.get('identity')
        self.fortress_error = None
        return self.fortress

    def status(self):
        return {'phase': self.phase, 'lastBackup': self.last_backup,
                'lastOrigin': self.last_origin, 'error': self.error,
                'viewers': self.viewers,
                'turns': self.turns,
                # WHICH turn, so the page has something to aim a stop at, and
                # whether one is already on its way out. Read from the slot
                # rather than tracked twice: `turns` is the claim and this is
                # the process, and a page that could see them disagree would
                # offer a stop for a turn that no longer has one.
                'turn': (running_turn and
                         {'session': running_turn['session'],
                          'stopping': running_turn['stopping']}),
                # Read, never written: `identify()` fills these in and the UI
                # names the fortress from them. `fortress` null with no
                # `fortressError` means DF is between fortresses, which is a
                # real answer and not a failure to get one.
                'fortress': self.fortress,
                'fortressError': self.fortress_error,
                # Whether this fortress's story is over. null when there is no
                # fortress to ask about, false when there is one and it is
                # still running, the marker's own fields when it is retired.
                # Nothing here ends a fortress: only `dfk fort --retire` writes
                # the marker, and nothing at all deletes the records (11.7).
                'retired': read_retirement(fort_key(self.fortress)),
                # WHO OWNS THE CLOCK, in one word, decided in one place.
                #
                # D2 says real-time or paused with no in-between, and ownership
                # follows from it: while a browser is connected the player owns
                # `pause_state` and the agent only reads it. With nobody
                # watching there is no player, so every pause is DF's own and
                # the agent may drive time as hard as it likes.
                #
                # `dfk run` asks this rather than deciding for itself, because
                # the alternative is announcement forensics -- telling DF's
                # re-pause apart from a person's -- and there is no reliable
                # way to do that. See EXECUTIVE-CORE.md 10.9.
                'timeOwner': 'player' if self.viewers else 'agent',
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
                detail = ''
                try:
                    name = await diagnostics.report_crash(
                        code, sibling_state(), harness=harness_tail(), transcript=turn_tail())
                    detail = f' Diagnostics were stored as {name}.'
                except Exception as error:
                    print(f'Could not upload crash diagnostics: {error}', flush=True)
                    detail = ' Crash diagnostics could not be uploaded.'
                self.error = (f'DF exited with code {code}. Previous R2 backup is unchanged; '
                              f'you can still back up the save files on disk.{detail}')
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
            # ONE TURN AT A TIME. Two turns against one fortress interleave
            # designations and undo each other's work, and neither can be told
            # what the other did.
            #
            # This is checked BEFORE the phase, and the order is the whole
            # point: a turn ends by saving, and for the length of that save the
            # phase is 'saving' or 'backing-up' while the turn is still held.
            # Phase-first, a request that arrives in that window is told 'No
            # game is running' -- which sends whoever reads it looking for a
            # crashed fortress instead of for the turn that is plainly running.
            if self.turns:
                raise web.HTTPConflict(text='A turn is already running.')
            if self.phase != 'playing':
                raise web.HTTPConflict(text='No game is running.')
            self.turns += 1

    async def turn_finished(self):
        # THE LOCK'S LIFETIME IS THE TURN, and this is why it is enforced here
        # rather than trusted to the turn: a turn that dies mid-sequence -- a
        # crash, a timeout, a killed container -- would otherwise leave the
        # player locked out of their own fortress with the game paused and
        # nothing left running that knows to let go.
        with suppress(Exception):
            if await screen.drop():
                print('screen: released a lock the turn left behind', flush=True)
        # Normally `dfk run` removes its own notice. This is the backstop for a
        # killed shell or container-side failure that prevented its EXIT trap.
        time_request.drop()
        async with self.lock:
            self.turns = max(0, self.turns - 1)
            # Under the lock, so the pin's lifetime on disk is exactly the
            # claim's lifetime in here. A pin that outlives its turn refuses
            # every gated verb for the rest of the container's life, on a
            # fortress nothing is wrong with -- the screen lock's failure in
            # another file, which is why `doctor` looks for this one too.
            clear_pin()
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
screen = Screen()


# -- turns ---------------------------------------------------------------
# A turn is a subprocess, its record is a file, and the two must agree even when
# the subprocess never starts. Everything below is arranged so that a turn is
# either visibly running, or has an exit status. There is no third state, because
# the third state is a sessions tab showing a turn that has been over for a day.


def write_record(key, record):
    """Publish a turn record atomically. A half-written record read by the UI
    (or by the next turn's carry-forward) is worse than a missing one."""
    turns = turns_dir(key)
    turns.mkdir(parents=True, exist_ok=True)
    temporary = turns / f'.{record["session"]}.json.tmp'
    temporary.write_text(json.dumps(record))
    temporary.replace(turns / f'{record["session"]}.json')


def read_records(key):
    """One fortress's turn records, newest first. Unreadable ones are skipped
    rather than failing the list: one bad file must not hide the rest."""
    records = []
    for path in sorted(turns_dir(key).glob('*.json'), reverse=True):
        try:
            records.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return records


def sweep_turns():
    """Close out turns the container died under.

    A record is written with exit=None while the turn runs, so a stop -- a
    redeploy, a platform eviction, a park that beat us to it -- leaves one that
    says "running" forever, and the UI would show it running forever with it.
    Nothing else notices, which is the same silent-state failure as an anchor
    that quietly stops being fixed. Run at startup, after the restore, so it also
    catches a record that came back from R2 mid-turn.

    Over EVERY fortress, not the loaded one -- and at boot there is no loaded
    one. A container that died under a turn on A and comes back to B would
    otherwise leave A's record saying "running" for ever, and nothing would ever
    look at it again (EXECUTIVE-CORE.md 11.6).
    """
    for fort in sorted((HARNESS / 'forts').glob('*/turns')):
        key = fort.parent.name
        for record in read_records(key):
            if record.get('exit') is None:
                record['exit'] = -1
                record['report'] = ((record.get('report') or '').rstrip() + '\n'
                                    'The container stopped while this turn was running. '
                                    'What it had already done to the fortress is done; '
                                    'what it had not is not.').strip()
                write_record(key, record)
                print(f'Turn {record["session"]} ({key}) was still running at shutdown; '
                      'marked lost.', flush=True)


def prune_turns(key):
    """Per fortress, and that is the point: a global bound lets a busy fortress
    evict a quiet one's entire history without either being over the limit."""
    for path in sorted(turns_dir(key).glob('*.json'), reverse=True)[KEEP_TURNS:]:
        path.unlink(missing_ok=True)
        path.with_suffix('.log').unlink(missing_ok=True)


# THE RUNNING TURN, so that something can be done to it while it runs.
#
# One slot and not a table, because one turn at a time is already enforced at
# the claim (Game.turn_started) -- a table would be a second, weaker copy of
# that fact, able to disagree with it.
#
# `proc` is the asyncio child the server holds. It is also the SAFETY ARGUMENT
# for signalling by process group: the turn is spawned with
# start_new_session=True, so the process group id IS this pid, and the kernel
# cannot recycle that pid while the child is still unreaped. `returncode is
# None` therefore means "that group is still mine", and it is checked before
# anything is signalled.
#
# `stopped` is INTENT, recorded here when the player asks, and it is why the
# record does not try to read a stop out of the exit code. It cannot: sudo
# re-raises the signal to itself, so what lands in `returncode` is -15, while a
# shell reporting the same death says 143, and a turn that TERMs itself for its
# own reasons is indistinguishable from either. What the player asked for is
# knowable only where they asked for it.
running_turn = None


async def run_turn(key, session, instruction):
    """Run one turn to completion, then save the fortress, then release it.

    `key` is sampled ONCE, by the caller, before the turn spawns, and every
    record this function writes goes there -- not to wherever the game happens
    to be by the time it finishes. A player who switches fortresses mid-turn
    must not split one turn's record across two directories
    (EXECUTIVE-CORE.md 11.5).

    Ordering is deliberate. The save happens BEFORE turn_finished(), so a second
    request arriving during it is refused as "a turn is already running" rather
    than as "no game is running" -- during a save the phase is not 'playing', and
    a caller told the fortress is gone will go looking for a crash that never
    happened.
    """
    global running_turn
    record = {'session': session, 'instruction': instruction, 'exit': None,
              'started': datetime.now(timezone.utc).isoformat(),
              'finished': None, 'report': '', 'save': None}
    write_record(key, record)
    log = turns_dir(key) / f'{session}.log'
    report = []
    try:
        with log.open('w') as sink:
            try:
                turn = await asyncio.create_subprocess_exec(
                    PLAY, instruction, cwd=saves.ROOT,
                    # ITS OWN SESSION, so the turn has a process group of its
                    # own to be stopped by. Without this the turn's children sit
                    # in the SERVER's group, and the group signal that stops a
                    # turn would stop the server with it.
                    start_new_session=True,
                    # The turn script names its own session directory from this,
                    # so the transcript and the record here share one id. WHICH
                    # fortress it writes that directory under is not passed here
                    # at all: it reads the pin, which names the same fortress
                    # this record is filed under. One copy of that fact rather
                    # than two that can disagree.
                    env={**os.environ, 'PLAY_SESSION': session},
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            except OSError as error:
                # The turn never started. Say so in the log rather than leaving a
                # record whose only evidence is an exit code nobody can explain.
                sink.write(f'could not start {PLAY}: {error}\n')
                record['exit'] = 127
                raise

            # The slot opens the moment there is something to stop, and only
            # then. Before this line there is no process and `stop` has nothing
            # to say but "no turn is running", which is the truth.
            running_turn = {'session': session, 'proc': turn,
                            'stopping': False, 'stopped': False}

            async def pump(stream, mark, keep):
                # Kept apart on the way in. Merging them is what once let pi's
                # own startup warning count as the turn's output, so a turn that
                # produced nothing read as a success. The log carries both,
                # marked; the REPORT is stdout alone.
                while line := await stream.readline():
                    text = line.decode('utf-8', 'replace')
                    sink.write(mark + text)
                    sink.flush()   # this file is the live tail; buffering hides it
                    if keep:
                        report.append(text)

            await asyncio.gather(pump(turn.stdout, '', True),
                                 pump(turn.stderr, '! ', False))
            record['exit'] = await turn.wait()
            # The marker /opt learned to need: without it a failed turn is
            # invisible, because a non-zero exit prints nothing by itself.
            sink.write(f'=== exit {record["exit"]} ===\n')
    except Exception as error:
        record['exit'] = record['exit'] if record['exit'] is not None else 1
        record['report'] = f'The turn could not be run: {error}'
        print('Turn failed to run:', error, flush=True)
    finally:
        # CLOSE THE SLOT FIRST. Everything below this can block -- the save
        # talks to DFHack and then to R2 -- and for the whole of that a stale
        # slot would offer a stop button for a turn whose process is already
        # reaped, pointing at a pid the kernel is free to hand to someone else.
        was = running_turn
        running_turn = None
        # WHAT THE PLAYER ASKED FOR, read from where they asked for it rather
        # than guessed from the exit code (see the slot's own comment). The
        # sentence is the one a turn lost to a container shutdown gets, and
        # deliberately the same: both are a turn cut off part-done, and the only
        # honest thing to say about either is which part.
        if was and was.get('stopped') and was['session'] == session:
            record['stopped'] = True
            record['report'] = ((record.get('report') or ''.join(report)).rstrip() + '\n'
                                'Stopped by you. What it had already done to the '
                                'fortress is done; what it had not is not.').strip()
        record['report'] = record['report'] or ''.join(report).strip()
        record['finished'] = datetime.now(timezone.utc).isoformat()
        # Save first, release second -- see the docstring. Both in the finally,
        # because a turn that is never released holds the container awake for
        # ever and can never be followed by another one.
        with suppress(Exception):
            record['save'] = await save_after_turn()
        write_record(key, record)
        prune_turns(key)
        await game.turn_finished()


async def save_after_turn():
    """Checkpoint what the turn did. A turn is the one thing that changes the
    fortress with nobody watching, so leaving its work unbacked until someone
    closes a tab is trusting a container to stay up for no reason.

    Never fatal to the turn: the work happened either way, and a failed upload
    is already recorded in the phase.
    """
    async with game.lock:
        if game.phase != 'playing':
            return 'skipped'
        try:
            game.phase = 'saving'
            return 'backed-up' if await game.save_and_back_up() else 'failed'
        except Exception as error:
            game.error = str(error)
            return f'failed: {error}'
        finally:
            # DF did not exit, so no outcome here may leave a phase that reads
            # as stoppable. Both of the good ones do: a landed snapshot leaves
            # 'backed-up' and nothing-to-save leaves 'ready', and the Worker
            # stops any container whose status says it is safe to stop -- which
            # would be killing a live fortress because the turn went WELL.
            # 'backup-failed' is the one that must survive: it is holding work
            # R2 lacks and wants a person.
            if game.phase in ('saving', 'backed-up', 'ready'):
                game.phase = 'playing'


async def restore_game():
    """Pull the fortress back from R2 before anything is allowed to start.

    Module level rather than nested inside launch(), so that a test can run the
    real startup path -- including the sweep -- without bringing up a display.
    """
    try:
        manifest = await saves.restore()
        if manifest:
            game.last_backup, game.last_origin = manifest['created'], manifest['origin']
        # After the restore, so it also catches a record that came back from R2
        # describing a turn the PREVIOUS container died under.
        sweep_turns()
        # And the pin, unconditionally -- not only when a container died mid
        # turn. save_after_turn() runs while the turn is still HELD, so every
        # post-turn snapshot contains a pin by construction: a pin in a backup
        # is the normal contents of a healthy backup, and restoring one would
        # hand the new container a turn that does not exist and a fortress
        # every gated verb refuses to touch.
        clear_pin()
        graphics_on()
        game.phase = 'ready'
    except Exception as error:
        game.phase = 'restore-failed'
        game.error = str(error)
        print('Restore failed; refusing to start DF:', error, flush=True)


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
    await game.identify()
    return web.json_response({**game.status(), 'screen': screen.status(),
                              'timeRequest': time_request.status()},
                             headers={'Cache-Control': 'no-store'})


def from_inside(request):
    """The screen lock is taken from inside the container, never from a tab.

    `dfk` reaches this over loopback; the Worker's requests arrive on the
    container's own interface and do not. Without this a stale browser tab
    could drop the lock out from under a turn that is mid-menu -- which is the
    exact collision the lock exists to prevent, arriving through the door
    marked "safety feature".
    """
    if request.remote not in ('127.0.0.1', '::1'):
        raise web.HTTPForbidden(text='The screen lock is held from inside the container.')


async def take_screen(request):
    from_inside(request)
    body = await request.json() if request.can_read_body else {}
    reason = str(body.get('reason', '')).strip()[:200] or 'driving the interface'
    return web.json_response(await screen.take('agent', reason))


async def drop_screen(request):
    from_inside(request)
    held = await screen.drop()
    return web.json_response({'released': held, **screen.status()})


async def put_time_request(request):
    from_inside(request)
    body = await request.json()
    try:
        request_id = str(body['id'])[:100]
        days = int(body['days'])
        start = int(body['startTick'])
        now = int(body['currentTick'])
    except (KeyError, TypeError, ValueError):
        raise web.HTTPBadRequest(text='Invalid time request.')
    state = str(body.get('state', 'waiting'))
    if (not request_id or days < 0 or start < 0 or now < 0
            or state not in ('running', 'paused', 'stalled', 'waiting')):
        raise web.HTTPBadRequest(text='Invalid time request.')
    return web.json_response(time_request.put(request_id, days, start, now, state))


async def drop_time_request(request):
    from_inside(request)
    body = await request.json() if request.can_read_body else {}
    return web.json_response({'released': time_request.drop(str(body.get('id', '')))})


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


async def start_turn(request):
    """Hand the fortress to the agent for one turn.

    Returns as soon as the turn is claimed and spawned, not when it finishes: a
    turn runs for minutes and nothing between here and the browser will hold a
    request open that long. The caller follows it through /api/turns.
    """
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text='Expected a JSON body.')
    instruction = str(body.get('instruction') or '').strip()
    if not instruction:
        raise web.HTTPBadRequest(text='Say what you want done.')
    if len(instruction) > 2000:
        raise web.HTTPBadRequest(text='That instruction is too long.')

    # Claim first, spawn second, and never the other way round: the claim is
    # what refuses the second click, and a spawn that precedes it is a turn that
    # already exists by the time anything checks. Same discipline the /command
    # endpoint at /opt needed, for the same reason (EXECUTIVE-CORE.md 2.6).
    #
    # The claim also comes before asking WHICH fortress, and that order is not
    # arbitrary either. `identify()` answers None whenever the phase is not
    # 'playing', and the last thing a turn does is save -- so a request arriving
    # in that window would be told "no fortress is loaded, open one from the
    # title screen" about a fortress that is loaded and a turn that is plainly
    # running. That is the exact misdirection turn_started() orders its own two
    # checks to avoid. Inside the claim the phase is guaranteed 'playing', so a
    # None here means genuinely no fortress, or DFHack could not be asked.
    await game.turn_started()
    try:
        # `identify(force=True)` rather than the cached answer: the cache is
        # five seconds old at worst, and five seconds is long enough for a
        # player to have left one fortress for another (11.5). A turn admitted
        # against a stale identity would file its record under a fortress it
        # never touched.
        key = fort_key(await game.identify(force=True))
        if not key:
            raise web.HTTPConflict(
                text=game.fortress_error and
                f'Cannot tell which fortress is loaded: {game.fortress_error}'
                or 'No fortress is loaded. Open one from the title screen first; '
                   'the container starts there and only a person can choose.')
        session = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        while (turns_dir(key) / f'{session}.json').exists():
            session += 'a'   # same second as a previous turn; never overwrite one
        # PIN THE FORTRESS BEFORE THE TURN EXISTS. Everything downstream -- the
        # turn script's session directory, every gated verb it runs -- resolves
        # through this file instead of asking the game a second time, so a
        # player who switches fortresses mid-turn moves the game and not the
        # turn's paperwork, and the gates refuse rather than writing this turn
        # into the fortress that arrived (EXECUTIVE-CORE.md 11.5).
        #
        # There is a gap between the claim above and this line. It is harmless
        # by construction: nothing reads the pin until the turn spawns, which
        # is the next statement, and the claim already refuses a second turn.
        write_pin(key, session)
        asyncio.create_task(run_turn(key, session, instruction))
    except Exception:
        await game.turn_finished()
        raise
    return web.json_response({'session': session, **game.status()}, status=202)


async def stop_turn(request):
    """Stop the running turn, because the player said so.

    NOT ROUTED THROUGH identify(). Every other turn endpoint asks which fortress
    is loaded and refuses if it cannot tell -- right for reading a history,
    wrong here. `identify()` fails on a DFHack that has stopped answering, and a
    DFHack that has stopped answering is one of the reasons a player reaches for
    this button. The running turn is a server-global fact; stopping it needs
    nobody's permission but the player's.

    Stopping is not destructive and there is no confirmation. What the agent has
    already done to the fortress is done -- it is in the running game -- and the
    save in run_turn's `finally` keeps it. Throwing that away instead would be
    reloading to undo a turn, which is the one thing this harness will not do.
    """
    session = request.match_info['session']
    turn = running_turn
    if not turn or turn['session'] != session:
        # Includes the ordinary race: the turn ended between the page's last
        # poll and the click. 404 rather than an error, because nothing is
        # wrong -- there is simply no longer a turn by that name to stop.
        raise web.HTTPNotFound(text='No turn by that name is running.')
    if turn['stopping']:
        raise web.HTTPConflict(text='That turn is already being stopped.')

    # INTENT BEFORE THE SIGNAL, both flags, and the order matters: the turn can
    # die between here and the next await, and the record is written by whoever
    # notices first. A stop recorded after the process is gone is a stop nobody
    # can prove happened.
    turn['stopping'] = True
    turn['stopped'] = True

    proc = turn['proc']
    if proc.returncode is not None:
        # Reaped already. Do not signal: with the child reaped the pid is the
        # kernel's to reuse, and the group that pid names may belong to somebody
        # else entirely. The turn is over; `stopped` above is already recorded,
        # and run_turn's `finally` will say so.
        return web.json_response({'stopped': session, 'note': 'the turn had already finished'})

    # The pgid IS the pid: the turn was spawned with start_new_session=True.
    try:
        stopper = await asyncio.create_subprocess_exec(
            *STOP, str(proc.pid),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(stopper.communicate(), timeout=30)
    except Exception as error:
        # BOTH FLAGS BACK. Intent-before-signal is right for the crossing race,
        # where the turn ends on its own a moment after the click and the
        # player did ask for the stop. A stopper that threw or exited non-zero
        # is not that: the turn may well still be running and go on to finish
        # by itself, and a record that says `Stopped by you` about a turn
        # nothing stopped is the instrument lying about its own failure.
        turn['stopping'] = turn['stopped'] = False
        raise web.HTTPInternalServerError(text=f'Could not stop the turn: {error}')
    said = out.decode('utf-8', 'replace').strip()
    print(f'Turn {session} stopped by request: {said or "no output"}', flush=True)
    if stopper.returncode != 0:
        turn['stopping'] = turn['stopped'] = False
        raise web.HTTPInternalServerError(
            text=f'Could not stop the turn: {said or f"stopper exited {stopper.returncode}"}')
    # Returns as soon as the processes are signalled, not when the record is
    # written: run_turn still has a save to do, and the page follows that
    # through /api/turns exactly as it follows a turn that ended on its own.
    return web.json_response({'stopped': session, 'note': said})


async def list_turns(request):
    """One fortress's turns -- the loaded one's.

    With no fortress loaded this is an empty list WITH A REASON, not a 500 and
    not the union of every fortress's history. The sessions tab is a record of
    what the agent did to the fortress in front of you, and mixing two of them
    is how a turn on A gets read as a turn on B.
    """
    key = fort_key(await game.identify())
    if not key:
        return web.json_response(
            {'turns': [],
             'reason': game.fortress_error and
             f'Cannot tell which fortress is loaded: {game.fortress_error}'
             or 'No fortress is loaded, so there are no turns to show.'},
            headers={'Cache-Control': 'no-store'})
    return web.json_response({'turns': read_records(key)[:KEEP_TURNS], 'fortress': key},
                             headers={'Cache-Control': 'no-store'})


async def turn_log(request):
    """The live tail of one turn, exactly as the turn produced it."""
    session = request.match_info['session']
    if not re.fullmatch(r'[0-9A-Za-z_-]{1,64}', session):
        raise web.HTTPBadRequest(text='Not a turn id.')
    key = fort_key(await game.identify())
    if not key:
        raise web.HTTPNotFound(text='No fortress is loaded, so there are no turn logs.')
    log = turns_dir(key) / f'{session}.log'
    if not log.is_file():
        raise web.HTTPNotFound(text='No log for that turn.')
    return web.Response(text=log.read_text(errors='replace'),
                        content_type='text/plain',
                        headers={'Cache-Control': 'no-store'})


async def turn_transcript(request):
    """What the agent DID, step by step, while the turn was running.

    Not a second copy of the log. The log is what `play` printed, and `play`
    captures pi's stdout in a command substitution -- deliberately, because an
    empty reply has to be catchable as a failure -- so nothing reaches it until
    the turn is over, and what lands then is the agent's closing report. For the
    whole length of a turn the log is genuinely empty, and a page with only the
    log to show says so: "(nothing yet)", about a container that has been
    working for four minutes.

    pi writes the play-by-play as it goes, one JSON line per step, and this
    serves that. The file is written by `agent` under umask 002 into a directory
    that is setgid `harness`; this process is `dwarf`, in that group, and reads
    it by GROUP permission. That is the whole of why it is readable, and it is
    the exact thing that once broke the same view at /opt: the file existed and
    the web process could not open it (JOURNAL 45).

    Three answers, kept apart:
      * no such turn                 -> 404, same as the log
      * a turn with no file yet      -> 200 and an empty list WITH A REASON; pi
                                        has not written its first line, which is
                                        a few seconds at the start of every turn
                                        and must not read as an error
      * a file                       -> its rows
    """
    session = request.match_info['session']
    if not re.fullmatch(r'[0-9A-Za-z_-]{1,64}', session):
        raise web.HTTPBadRequest(text='Not a turn id.')
    key = fort_key(await game.identify())
    if not key:
        raise web.HTTPNotFound(text='No fortress is loaded, so there are no transcripts.')
    # Against the RECORD, not against the session file: the record is what makes
    # this a turn of this fortress, and it is written before the turn spawns.
    if not (turns_dir(key) / f'{session}.json').is_file():
        raise web.HTTPNotFound(text='No such turn.')
    path = session_file(key, session)
    if path is None:
        return web.json_response(
            {'rows': [], 'reason': 'The agent has not written its first step yet.'},
            headers={'Cache-Control': 'no-store'})
    try:
        rows = read_transcript(path)
    except OSError as error:
        # Readable a moment ago is not readable now: pruning runs at the start of
        # every turn. Say which, rather than blaming the agent for writing nothing.
        return web.json_response({'rows': [], 'reason': f'Could not read the turn: {error}'},
                                 headers={'Cache-Control': 'no-store'})
    return web.json_response({'rows': rows}, headers={'Cache-Control': 'no-store'})


EXPORT_HEADINGS = {'user': 'PROMPT', 'think': 'THINKING', 'say': 'AGENT', 'out': 'OUTPUT'}


async def turn_transcript_text(request):
    """One turn, WHOLE, as plain text -- the export the pane deliberately is not.

    The pane caps every step and keeps the last TRANSCRIPT_ROWS of them, which
    is right for something polled every three seconds and wrong for the one
    thing a person copying a turn out for analysis needs: all of it. So this is
    fetched once, and nothing in it is cut -- including the prompt the agent was
    handed, which the pane drops as noise and an analysis needs as evidence.

    Plain text and not pi's JSONL: every tool result in the JSONL is a
    JSON-escaped string, which is unreadable to a person and costly to a model.
    Served inline, so it opens in a tab where select-all works; the filename is
    for Save As.

    The guards are the transcript's own, in the same order, so this cannot be a
    way round them.
    """
    session = request.match_info['session']
    if not re.fullmatch(r'[0-9A-Za-z_-]{1,64}', session):
        raise web.HTTPBadRequest(text='Not a turn id.')
    key = fort_key(await game.identify())
    if not key:
        raise web.HTTPNotFound(text='No fortress is loaded, so there are no transcripts.')
    record_path = turns_dir(key) / f'{session}.json'
    if not record_path.is_file():
        raise web.HTTPNotFound(text='No such turn.')
    path = session_file(key, session)
    if path is None:
        # Pruning is the usual reason, and saying so is the difference between
        # "the agent did nothing" and "that turn is too old to have kept". The
        # twenty is the turn script's housekeeping, not a constant here.
        raise web.HTTPNotFound(
            text='This turn has no transcript on disk: either the agent never wrote a '
                 'step, or it has been pruned -- a fortress keeps its last 20 transcripts.')
    try:
        rows = read_transcript(path, full=True)
        record = json.loads(record_path.read_text())
    except (OSError, ValueError) as error:
        raise web.HTTPNotFound(text=f'Could not read the turn: {error}')
    finished = record.get('finished')
    lines = [f'TURN {session}  ({key})',
             f'ASKED: {(record.get("instruction") or "").strip()}',
             f'STARTED: {record.get("started") or "?"}',
             (f'FINISHED: {finished}  exit {record.get("exit")}'
              + ('  (stopped)' if record.get('stopped') else '')) if finished
             else 'STILL RUNNING: this is the transcript so far.',
             'NOT INCLUDED: the system prompt, which is pi\'s own plus /app/AGENT.md '
             'as deployed when the turn ran.',
             '']
    for row in rows:
        if row['kind'] == 'cmd':
            lines += [f'$ {row["text"]}', '']
        else:
            lines += [f'--- {EXPORT_HEADINGS.get(row["kind"], row["kind"].upper())} ---',
                      row['text'], '']
    return web.Response(text='\n'.join(lines), content_type='text/plain', charset='utf-8',
                        headers={'Cache-Control': 'no-store',
                                 'Content-Disposition': f'inline; filename="{session}.txt"'})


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


async def manifest(request):
    """What makes the page installable on a phone.

    Served from the ROOT rather than out of /assets/, because a manifest's
    default scope is its own directory: at /assets/manifest.webmanifest the
    installed app would be scoped to /assets/ and every real page would open
    in a browser tab instead. `scope` is set explicitly as well, but the two
    agreeing is what keeps that trap shut.
    """
    return web.FileResponse('/app/assets/manifest.webmanifest',
                            headers={'Content-Type': 'application/manifest+json',
                                     'Cache-Control': 'no-cache'})


def place_api_key():
    """Move OPENROUTER_API_KEY out of this process's environment and into a
    file the agent's user can read. Returns whether a key was found.

    Deployed, what moves is a placeholder rather than a credential, and the
    empty case still means what it says: no key anywhere, so turns refuse.
    """
    key = os.environ.pop('OPENROUTER_API_KEY', None)
    if not key:
        print('No OPENROUTER_API_KEY; turns will refuse to run.', flush=True)
        return False
    try:
        KEYFILE.parent.mkdir(parents=True, exist_ok=True)
        # 0o640 and the group the agent is in: readable by the agent, by nobody
        # else. Written before the mode is set would leave a window at 0o644.
        handle = os.open(KEYFILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
        with os.fdopen(handle, 'w') as out:
            out.write(key)
    except OSError as error:
        # Loud, and NOT fatal. A key that cannot be placed means the AGENT
        # cannot play; it does not mean the PLAYER cannot. Raising here ran
        # out of the startup context and the container never opened its port,
        # so a fortress nobody could reach was the punishment for a misplaced
        # secret. The turn script says the same thing again when it is run.
        print(f'Could not place the API key at {KEYFILE}: {error}\n'
              '  Turns will refuse to run. The game itself is unaffected.',
              flush=True)
        return False
    try:
        os.chown(KEYFILE, -1, grp.getgrnam('harness').gr_gid)
    except (KeyError, OSError):
        # A checkout rather than the image. One principal, so 0o640 owned by
        # this user is already exactly right.
        pass
    return True


# THE HELPER PROCESSES, by name, so that a crash report can say what became of
# them. They were a local list inside launch(), which is fine for shutting them
# down and useless for the question that actually gets asked.
#
# DF exits with code 1 and NOTHING in any of its own logs when its X server goes
# away: Xlib's default IO error handler calls exit(1) before DF can write a word.
# The first production crash report was exactly that, and it could not be
# answered from what it collected, because the cause was a sibling's death and
# the report only ever held DF's four files. An exit code against a name here is
# the datum that would have answered it on its own.
SIBLINGS = {}


async def start_sibling(name, *argv):
    """Start a helper with its output kept somewhere a crash report can read it.

    Xvfb and x11vnc were spawned with no stdout or stderr argument at all, which
    means they inherited THIS process's -- a pipe to the runtime, not a file.
    Whatever Xvfb said on its way out went into that pipe and nothing can tail a
    pipe after the fact, so the one message that would have named the fault was
    thrown away by default.

    Failing to open the log is NOT a reason to refuse to boot. Fall back to
    inheriting, exactly as before, and let the crash report say the log is
    missing -- a container that will not start is a worse outcome than a
    container whose diagnostics are as thin as they were last week.
    """
    sink = None
    path = diagnostics.sibling_log(name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        sink = path.open('wb')
    except OSError as error:
        print(f'Could not open {path} for {name}, so its output stays uncollected: {error}',
              flush=True)
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, stdout=sink, stderr=asyncio.subprocess.STDOUT if sink else None)
    finally:
        if sink:
            sink.close()  # the child holds its own dup; this end is done with it
    SIBLINGS[name] = process
    return process


# THE HARNESS'S OWN VOICE, kept where a crash report can quote it.
#
# server.py says things -- 13 bare print()s and every traceback aiohttp raises --
# and all of it went to PID 1's stdout, which is a pipe to the runtime. A pipe
# cannot be read back, so at the moment a crash report was being written the one
# process still alive and still knowing things had no way to include what it
# knew. This keeps the last N chunks in memory, which is enough precisely
# BECAUSE the harness survives the crashes it reports: it is DF that dies.
HARNESS_OUTPUT = collections.deque(maxlen=4000)


class Tee:
    """A stream that also remembers, for stdout and stderr both.

    stderr matters more than stdout here: an unhandled exception in a handler is
    the kind of thing that precedes a bad shutdown, and it has never been in any
    diagnostic we store. Everything still goes to the real stream at the same
    time, so `wrangler tail` is unchanged.
    """
    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        HARNESS_OUTPUT.append(text)
        return self.stream.write(text)

    def flush(self):
        return self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def harness_tail(limit=None):
    text = ''.join(HARNESS_OUTPUT)
    return {'kept': len(text), 'tail': text[-(limit or diagnostics.HARNESS_TAIL):]}


def read_pin():
    """The turn in flight, if any, WITHOUT asking DF anything.

    A crash handler cannot call identify(): DF is what died, so every question
    put to it times out or throws, inside the one code path that must not. The
    pin is on disk, written at turn start and removed at turn end, and it names
    the key and session exactly. No pin means no turn was running, which is an
    answer rather than a failure.
    """
    try:
        text = pin_path().read_text()
    except OSError:
        return {}
    return dict(line.split('=', 1) for line in text.splitlines() if '=' in line)


def turn_tail():
    """The transcript of the turn that was running when DF died, if one was.

    The agent's own words are the only record of what was being ASKED of the
    game in its last seconds. A crash 68 seconds after a scratch script failed
    is a very different report to read when you can see what the script was
    trying to do.
    """
    pin = read_pin()
    key, session = pin.get('key'), pin.get('session')
    if not key or not session:
        return {}
    return {'key': key, 'session': session, 'started': pin.get('started'),
            **diagnostics.tail(turns_dir(key) / f'{session}.log', diagnostics.TURN_TAIL)}


def sibling_state():
    """What became of each helper, at the moment DF died.

    `returncode` is None while a child is alive and asyncio fills it in as soon
    as the process is reaped, so -9 against xvfb is a kill (the OOM killer, or
    something else with a signal), a positive number is a crash of its own, and
    None means the display was never the problem.
    """
    return {name: {'pid': process.pid, 'exit': process.returncode}
            for name, process in SIBLINGS.items()}


async def launch(app):
    # Both principals write under the harness directory, which is setgid to the
    # group they share. setgid fixes the GROUP and not the MODE, so without this
    # DF's Lua writes the anchor 0o644 and the agent cannot update it.
    os.umask(0o002)
    place_api_key()
    children = []
    children.append(await start_sibling('xvfb', 'Xvfb', ':99', '-screen', '0', '1280x800x24', '-nolisten', 'tcp'))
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
    children.append(await start_sibling(
        'x11vnc', 'x11vnc', '-display', ':99', '-localhost', '-rfbport', '5900',
        '-forever', '-shared', '-nopw', '-xkb', '-noxdamage', '-quiet',
        '-nonap', '-threads', '-defer', '5', '-wait', '5'))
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


@web.middleware
async def revalidate_assets(request, handler):
    """The page and its code have to redeploy together.

    index.html is no-store, but the stylesheet and the script were cacheable
    with no headers at all -- so a redeploy could hand a browser new markup and
    its own stale code, which is a page with tabs in it and nothing that knows
    what a tab is. `no-cache` is revalidate-then-reuse, not don't-store: the
    browser still gets a 304 and the bytes off disk when nothing has changed.
    """
    response = await handler(request)
    if request.path.startswith('/assets/'):
        response.headers['Cache-Control'] = 'no-cache'
    return response


def make_app(startup=True):
    """The route table, on its own, so something other than a container can hold it.

    `startup=False` leaves out the cleanup context that raises Xvfb, x11vnc and
    DF. That is what lets a unit test drive the ENDPOINTS -- POST a turn, read
    the record back, fetch the log -- without a game, which is the only tier
    below 3 where the HTTP round trip has ever been exercised end to end. The
    handlers are the same objects either way; nothing about the wiring is
    special-cased for tests.
    """
    app = web.Application(client_max_size=4096)
    if startup:
        app.cleanup_ctx.append(launch)
    app.add_routes([web.get('/', home), web.get('/manifest.webmanifest', manifest),
                    web.get('/api/status', status),
                    web.post('/api/start', start), web.post('/api/backup', retry_backup),
                    web.post('/api/save', save_game), web.post('/api/turn', start_turn),
                    web.get('/api/turns', list_turns),
                    web.post('/api/screen/take', take_screen),
                    web.post('/api/screen/drop', drop_screen),
                    web.post('/api/time/request', put_time_request),
                    web.post('/api/time/drop', drop_time_request),
                    web.post('/api/turns/{session}/stop', stop_turn),
                    web.get('/api/turns/{session}/log', turn_log),
                    web.get('/api/turns/{session}/transcript', turn_transcript),
                    web.get('/api/turns/{session}/transcript.txt', turn_transcript_text),
                    web.get('/websockify', websocket)])
    app.router.add_static('/novnc/', '/usr/share/novnc', show_index=False)
    app.router.add_static('/assets/', '/app/assets', show_index=False)
    app.middlewares.append(revalidate_assets)
    return app


time_request = TimeRequest()

# Guarded so the module can be imported by a test. Everything above is
# declarative; nothing starts until this runs.
if __name__ == '__main__':
    # Here and not at import: a test that imports this module must not have its
    # own output quietly rerouted, and the comment above is the rule -- nothing
    # starts until this runs.
    sys.stdout, sys.stderr = Tee(sys.stdout), Tee(sys.stderr)
    web.run_app(make_app(), host='0.0.0.0', port=8080, shutdown_timeout=30)
