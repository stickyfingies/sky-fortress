"""One-way diagnostic uploads to the Worker's private R2 bridge."""
import json
import os
from pathlib import Path
import uuid
from datetime import datetime, timezone

import aiohttp


BASE = os.environ.get('DIAGNOSTICS_URL', 'http://diagnostics.internal')
ROOT = Path(os.environ.get('DF_ROOT', '/opt/df'))
HARNESS = 'harness'
LOGS = ('stdout.log', 'stderr.log', 'gamelog.txt', 'errorlog.txt')
TAIL_BYTES = 128 * 1024
# The helper processes whose own output is kept on disk, and a much smaller cap
# for them. A real crash report measured 0.27 MiB against the Worker's 1 MiB
# limit with DF's four tails alone; two more at 128K each would crowd it for
# logs that are a handful of lines on their worst day.
SIBLING_LOGS = ('xvfb', 'x11vnc')
SIBLING_TAIL = 16 * 1024
# The harness's own voice, and the turn that was in flight. Both are bounded
# well under DF's 128K because the payload is shared: four DF tails already
# measured 0.27 MiB of a real crash against the Worker's 1 MiB limit.
HARNESS_TAIL = 64 * 1024
TURN_TAIL = 64 * 1024
CGROUP = Path('/sys/fs/cgroup')


def stamp():
    now = datetime.now(timezone.utc)
    return now, f'{now:%Y%m%dT%H%M%S.%fZ}-{uuid.uuid4().hex}.json'


async def put(kind, document, name=None):
    """Store one immutable JSON document. There is deliberately no read path.

    `name` is passed in when the caller has already stamped the document, so the
    filename and the `created` field describe ONE moment. They used to be two
    separate stamp() calls microseconds apart, which is a small lie of exactly
    the kind that costs an hour when someone is correlating a crash against a
    deploy log at three in the morning.
    """
    name = name or stamp()[1]
    body = json.dumps(document, ensure_ascii=False, indent=2).encode()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        async with session.put(f'{BASE}/{kind}/{name}', data=body,
                               headers={'Content-Type': 'application/json'}) as response:
            response.raise_for_status()
    return name


def tail(path, limit=TAIL_BYTES):
    try:
        with path.open('rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - limit))
            return {'size': size, 'tail': handle.read().decode('utf-8', 'replace')}
    except OSError as error:
        return {'error': str(error)}


def harness_dir():
    # A function and not a constant, for the reason server.turns_dir() is one:
    # DFK_HARNESS is what a test points somewhere else, and a constant computed
    # at import would name the real container's harness directory forever.
    return Path(os.environ.get('DFK_HARNESS', str(ROOT / HARNESS)))


def sibling_log(name):
    """Where a helper process's own output is kept.

    ONE owner for this path. server.py opens these to write and report_crash()
    reads them back, and a second spelling in either place is a crash report
    that quietly collects an empty file forever.
    """
    return harness_dir() / f'{name}.log'


def memory():
    """What the kernel will say about an OOM kill, because nothing else will.

    A process killed by the OOM killer prints NOTHING to its own stdout, and
    `dmesg` inside the container is "Operation not permitted". So when the
    display dies because the container ran out of memory, the only evidence
    that survives is the cgroup's own counter. `oom_kill` is cumulative and
    non-zero means it happened -- proof, rather than the inference the first
    crash report left us making.
    """
    found = {}
    try:
        for line in (CGROUP / 'memory.events').read_text().split('\n'):
            key, _, value = line.partition(' ')
            if key and value.strip().isdigit():
                found[key] = int(value)
    except OSError as error:
        found['error'] = str(error)
    for name in ('memory.current', 'memory.max', 'memory.peak'):
        try:
            text = (CGROUP / name).read_text().strip()
        except OSError:
            continue
        found[name] = int(text) if text.isdigit() else text
    return found


def display():
    """Was the X server still there when DF died?

    The crash this was written for was DF losing its X connection: Xlib's
    default IO error handler calls exit(1), so DF dies with code 1, no fatal
    line, no XIO message, and a log that simply stops mid-sentence. From DF's
    own four logs that is indistinguishable from any other silent death. This
    separates "the display was gone" from "the display was fine and the
    connection broke", which are different faults with different fixes.
    """
    name = os.environ.get('DISPLAY', ':99')
    socket = Path('/tmp/.X11-unix') / f"X{name.lstrip(':').split('.')[0]}"
    return {'display': name, 'socket': str(socket), 'present': socket.exists()}


async def report_crash(code, siblings=None, harness=None, transcript=None):
    """Store one crash, with the evidence DF's own logs structurally cannot hold.

    The first production crash report was unanswerable, and not for want of
    detail: it collected DF's four logs faithfully, and the cause was not in
    them and could not have been. DF had exited 1 because its X SERVER went
    away underneath it, and Xvfb's death is invisible in every file DF writes.
    Hence `siblings` (what became of the helpers), `memory` (whether the kernel
    OOM-killed one of them) and `display` (whether the X socket was still
    there) -- each one a fact about a process that is not DF.
    """
    now, name = stamp()
    return await put('crashes', {
        'kind': 'dwarf-fortress-crash',
        'created': now.isoformat(),
        'exitCode': code,
        'siblings': siblings or {},
        'display': display(),
        'memory': memory(),
        'harness': harness or {},
        'turn': transcript or {},
        'logs': {log: tail(ROOT / log) for log in LOGS},
        'harnessLogs': {log: tail(sibling_log(log), SIBLING_TAIL)
                        for log in SIBLING_LOGS},
    }, name=name)
