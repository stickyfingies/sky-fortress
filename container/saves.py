"""Immutable chunked snapshots; publish latest only after every upload succeeds."""
import hashlib
import grp
import json
import os
from pathlib import Path
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone

import aiohttp

CHUNK_SIZE = 16 * 1024 * 1024
ROOT = Path(os.environ.get('DF_ROOT', '/opt/df'))
BASE = os.environ.get('SAVE_URL', 'http://saves.internal')
# DF does NOT keep saves in the install directory. It writes them to the XDG
# data directory, which the image pins to <ROOT>/userdata via XDG_DATA_HOME.
# Backing up ROOT/save instead silently archives an empty folder, so verify
# this against a real DF process (test_integration.py) rather than trusting it.
# Bump when save locations move, so old snapshots are recognised rather than
# tripping the "unexpected save path" guard and blocking startup.
LAYOUT = 'xdg'
USER_DATA = Path('userdata/Bay 12 Games/Dwarf Fortress')
SAVE = USER_DATA / 'save'
# The harness's own state: the fortress anchor, the delta cursors, the job feed,
# and the agent's pinned session directory. None of it is DF's, and none of it is
# reconstructible -- lose the anchor and the fortress forgets where its entrance
# is, lose the report cursor and every past event is announced again as news.
# Both failures are quiet, which is the reason this is archived rather than
# treated as scratch. See EXECUTIVE-CORE.md 2.2 and 8.1.
HARNESS = 'harness'
SAVE_DIRS = ('prefs', str(SAVE), str(USER_DATA / 'data/installed_mods'),
             str(USER_DATA / 'mods'), HARNESS)
# LAYOUT is deliberately NOT bumped for this. It guards against save locations
# having MOVED, and nothing moved -- a path was added. Widening SAVE_DIRS keeps
# older snapshots restorable (they simply carry no harness state, and the anchor
# is re-established on first use), where a bump would make every existing
# snapshot read as "predates the fix" and be ignored, which for a deployed
# fortress means discarding it. The cost is one-directional: a snapshot written
# by this version, restored by a version that predates it, trips the
# "unexpected save path" guard. That only matters while a rollout is half-done.


class NoSaveData(RuntimeError):
    """Raised rather than publishing a snapshot that contains no fortress."""


def has_save_data():
    return any(path.is_file() for path in (ROOT / SAVE).rglob('*'))


async def put(session, path, data):
    async with session.put(BASE + path, data=data) as response:
        response.raise_for_status()


async def backup(origin='clean-exit'):
    """origin records how the save was produced: a normal DF exit, or a DFHack
    quicksave taken while the game was still running. Both are complete saves;
    the distinction is surfaced so a restore point is never mysterious."""
    # An empty archive uploads perfectly happily and reports success, which is
    # how a wrong save path went unnoticed. Never call that a backup.
    if not has_save_data():
        raise NoSaveData('No save data on disk; refusing to publish an empty snapshot.')
    snapshot = str(uuid.uuid4())
    manifest = {'version': '53.16', 'layout': LAYOUT, 'snapshot': snapshot, 'origin': origin,
                'created': datetime.now(timezone.utc).isoformat(), 'parts': []}
    with tempfile.TemporaryFile() as archive:
        with tarfile.open(fileobj=archive, mode='w:gz') as tar:
            for name in SAVE_DIRS:
                if (ROOT / name).exists():
                    tar.add(ROOT / name, arcname=name)
        archive.seek(0)
        timeout = aiohttp.ClientTimeout(total=600)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while chunk := archive.read(CHUNK_SIZE):
                path = f'/snapshots/{snapshot}/part-{len(manifest["parts"]):05d}'
                await put(session, path, chunk)
                manifest['parts'].append({'path': path, 'sha256': hashlib.sha256(chunk).hexdigest(), 'size': len(chunk)})
            encoded = json.dumps(manifest).encode()
            await put(session, f'/snapshots/{snapshot}/manifest.json', encoded)
            await put(session, '/latest.json', encoded)
    return manifest


async def restore():
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600)) as session:
        async with session.get(BASE + '/latest.json') as response:
            if response.status == 404:
                return None
            response.raise_for_status()
            manifest = json.loads(await response.read())
        if manifest['version'] != '53.16':
            raise ValueError('Save version does not match installed DF version')
        if manifest.get('layout') != LAYOUT:
            # Snapshots written before the save path was corrected archived the
            # install-dir save/, which DF never wrote to, so they cannot hold a
            # fortress. Start fresh instead of failing to boot on an empty one.
            print(f'Ignoring pre-{LAYOUT} snapshot from {manifest.get("created")}: '
                  'it predates the save-path fix and holds no fortress.', flush=True)
            return None
        with tempfile.TemporaryFile() as archive:
            for part in manifest['parts']:
                expected_prefix = f'/snapshots/{manifest["snapshot"]}/part-'
                if not part['path'].startswith(expected_prefix):
                    raise ValueError('Invalid snapshot part')
                async with session.get(BASE + part['path']) as response:
                    response.raise_for_status()
                    digest = hashlib.sha256()
                    size = 0
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        archive.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                    if digest.hexdigest() != part['sha256'] or size != part['size']:
                        raise ValueError('Save checksum mismatch')
            archive.seek(0)
            with tarfile.open(fileobj=archive, mode='r:gz') as tar:
                members = tar.getmembers()
                for member in members:
                    if not any(member.name == p or member.name.startswith(p + '/') for p in SAVE_DIRS):
                        raise ValueError('Unexpected save path')
                    if not (member.isfile() or member.isdir()):
                        raise ValueError('Save archive contains a link or special file')
                tar.extractall(ROOT, members=members, filter='data')
    regroup_harness()
    manifest.setdefault('origin', 'clean-exit')  # snapshots predating origin
    return manifest


def regroup_harness():
    """Give the restored harness directory back to the shared group.

    Two principals write here -- the game as `dwarf`, the agent as `agent` --
    and they share only the `harness` group (see the Dockerfile). A restore
    undoes that: tarfile extracting as a non-root user cannot set ownership, so
    every file comes back owned by whoever ran the restore, and the `data`
    filter deliberately strips the setgid bit that would have fixed the group on
    anything written afterwards.

    Nothing about that is visible at restore time. It surfaces one turn later as
    an agent that can read the fortress's anchor and not update it, on a
    fortress that worked perfectly before it was put away.
    """
    try:
        gid = grp.getgrnam('harness').gr_gid
    except KeyError:
        # No such group: this is a checkout, not the image. One principal, so
        # there is nothing to share and nothing to repair. Say so rather than
        # returning silently, so a container that somehow lost the group does
        # not look like a normal restore.
        print('No `harness` group; leaving restored ownership alone.', flush=True)
        return
    root = ROOT / HARNESS
    if not root.is_dir():
        return
    # Only what is actually wrong. Everything a restore writes is owned by this
    # process, so it is all chownable -- but a file some other principal made
    # since is not, and failing the whole restore over one of those would trade
    # a quiet problem for a loud unrelated one. Anything already correct is left
    # alone, and anything wrong that cannot be fixed still raises.
    for path in [root, *root.rglob('*')]:
        mode = path.stat().st_mode
        # g+w on everything; setgid on directories, so that what the OTHER
        # principal creates here later lands in the shared group too.
        want = (mode & 0o7777) | (0o2070 if path.is_dir() else 0o060)
        if path.stat().st_gid != gid:
            os.chown(path, -1, gid)
        if mode & 0o7777 != want:
            os.chmod(path, want)
