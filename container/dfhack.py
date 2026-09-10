"""Drive the running game through DFHack's RPC port (localhost:5000 by default).

DFHack is what makes an unattended save possible: without it there is no way to
ask DF to save, and injecting keystrokes into a modal UI can hit "Abandon
Fortress" as easily as "Save".
"""
import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import time

import saves

# The RPC client binary. Overridable so a test can substitute a shim that can be
# made to fail on demand: the install tree is root-owned (see the Dockerfile), so
# a test running as `dwarf` can no longer break the real one in place, and
# "a save that cannot be confirmed leaves DF running" is too important to stop
# testing. Production never sets it.
RUN = Path(os.environ.get('DFHACK_RUN') or saves.ROOT / 'dfhack-run')
# quicksave only *requests* a save; DF consumes the request on a world tick and
# then writes for a while. Large forts are slow, so allow generous headroom.
SAVE_TIMEOUT = float(os.environ.get('SAVE_TIMEOUT', 300))
# Seconds of no writes before a save counts as finished. Generous, because
# declaring completion early would archive a half-written fortress.
QUIET_FOR = float(os.environ.get('QUIET_FOR', 5))


class DFHackError(RuntimeError):
    pass


async def run(*command):
    """Run a DFHack command. Raises on anything but a clean exit."""
    try:
        process = await asyncio.create_subprocess_exec(
            str(RUN), *command, cwd=saves.ROOT,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as error:
        raise DFHackError(f'Cannot run dfhack-run: {error}') from error
    stdout, stderr = await process.communicate()
    # dfhack-run reports command failures on stdout, in colour, and exits 1.
    output = (stdout + stderr).decode('utf-8', 'replace')
    if process.returncode != 0:
        raise DFHackError(f'{command[0]}: {strip(output) or "no output"}')
    return output


def strip(text):
    """Drop ANSI colour and the locale warning dfhack-run prints on every call,
    so error messages carry the actual failure and nothing else."""
    text = re.sub(r'\x1b\[[0-9;]*m', '', text)
    return '\n'.join(line for line in text.splitlines()
                     if line.strip() and '_S_create_c_locale' not in line).strip()


async def wait_ready(timeout=60):
    """DFHack binds its RPC port a little after DF's window appears, so anything
    that talks to it right after launch has to wait the gap out."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return await probe()
        except DFHackError as error:
            if 'Could not connect' not in str(error) or time.monotonic() > deadline:
                raise
            await asyncio.sleep(0.5)


async def probe():
    """One round trip for every field the save loop watches."""
    output = await run('lua', '''
local m = df.global.plotinfo.main
-- WHICH fortress, not merely whether one is loaded. The server pins a turn to
-- an identity and the UI names it; both need this in the same round trip the
-- save loop already makes (EXECUTIVE-CORE.md 11.5). reqscript failing here is
-- left fatal on purpose: the marker then never prints and probe() raises,
-- rather than reporting a fortress with no name to anything downstream.
local function quote(s)
    -- A site name comes out of the game's own name generator, so it is not
    -- trusted to be JSON-safe just because it never has been yet. %q escapes
    -- the quote and the backslash exactly as JSON wants; the control characters
    -- it would escape DF's way are flattened first, so the two agree.
    return string.format('%q', (tostring(s or ''):gsub('%c', ' ')))
end
local id = reqscript('dfkit/util').site_identity()
local identity = 'null'
if id then
    identity = string.format('{"id1":%d,"id2":%d,"site":%d,"name":%s,"world":%s}',
        id.id1, id.id2, id.site, quote(id.name), quote(id.world))
end
print(string.format('@@{"paused":%s,"request":%s,"timer":%d,"stage":%d,"map":%s,"fort":%s,"identity":%s}',
    tostring(df.global.pause_state), tostring(m.autosave_request), m.autosave_timer,
    m.save_progress.stage, tostring(dfhack.isMapLoaded()), tostring(dfhack.world.isFortressMode()),
    identity))
''')
    # DF and DFHack both write unrelated noise to stdout, so anchor on a marker.
    match = re.search(r'@@(\{.*\})', strip(output))
    if not match:
        raise DFHackError(f'Unreadable DFHack state: {strip(output)[:200]}')
    return json.loads(match.group(1))


def newest_mtime():
    """Newest mtime in DF's real save directory. DF rotates old autosaves away
    mid-save, so a file can vanish between listing and stat; that is normal."""
    newest = 0.0
    for path in (saves.ROOT / saves.SAVE).rglob('*'):
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


async def save_now():
    """Make DF write a real save, and return only once it is complete on disk.

    Raises unless the save is confirmed, so callers can treat success as
    "the fortress is safely on disk" and never guess.
    """
    before = await wait_ready()
    if not before['map'] or not before['fort']:
        raise DFHackError('No fortress is loaded, so there is nothing to save.')
    baseline = newest_mtime()
    try:
        # A paused fort may never process the autosave request, so run unpaused
        # until the save lands. Put the pause back the way the player left it.
        if before['paused']:
            await run('lua', 'df.global.pause_state = false')
        await run('quicksave')
        return await wait_for_save(baseline)
    finally:
        if before['paused']:
            with suppress(DFHackError):
                await run('lua', 'df.global.pause_state = true')


async def wait_for_save(baseline):
    """Wait for DF to write the save and then go quiet.

    Completion is judged from writes stopping, plus DF clearing the request it
    was handed. save_progress.stage is deliberately NOT part of the test:
    quicksave.lua zeroes it by hand before asking for a save, which means it is
    not reliably zero at rest, and gating on it hangs until the timeout.
    """
    deadline = time.monotonic() + SAVE_TIMEOUT
    latest, changed_at, state = baseline, None, {}
    while time.monotonic() < deadline:
        await asyncio.sleep(1)
        current = newest_mtime()
        if current != latest:  # != not >: a rotation can lower the newest mtime
            latest, changed_at = current, time.monotonic()
        state = await probe()
        if changed_at is None or state['request']:
            continue  # nothing written yet, or DF still owes us the save
        if time.monotonic() - changed_at >= QUIET_FOR:
            return latest
    # Say which condition was stuck; a bare timeout taught us nothing last time.
    raise DFHackError(
        'Timed out waiting for DF to finish writing the save. '
        f'Watched {saves.ROOT / saves.SAVE} (baseline={baseline}, latest={latest}, '
        f'wrote={changed_at is not None}); DF reported {state}.')
