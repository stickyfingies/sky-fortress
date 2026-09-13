"""One-way diagnostic uploads to the Worker's private R2 bridge."""
import json
import os
from pathlib import Path
import uuid
from datetime import datetime, timezone

import aiohttp


BASE = os.environ.get('DIAGNOSTICS_URL', 'http://diagnostics.internal')
ROOT = Path(os.environ.get('DF_ROOT', '/opt/df'))
LOGS = ('stdout.log', 'stderr.log', 'gamelog.txt', 'errorlog.txt')
TAIL_BYTES = 128 * 1024


def stamp():
    now = datetime.now(timezone.utc)
    return now, f'{now:%Y%m%dT%H%M%S.%fZ}-{uuid.uuid4().hex}.json'


async def put(kind, document):
    """Store one immutable JSON document. There is deliberately no read path."""
    _, name = stamp()
    body = json.dumps(document, ensure_ascii=False, indent=2).encode()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        async with session.put(f'{BASE}/{kind}/{name}', data=body,
                               headers={'Content-Type': 'application/json'}) as response:
            response.raise_for_status()
    return name


def tail(path):
    try:
        with path.open('rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TAIL_BYTES))
            return {'size': size, 'tail': handle.read().decode('utf-8', 'replace')}
    except OSError as error:
        return {'error': str(error)}


async def report_crash(code):
    now, _ = stamp()
    return await put('crashes', {
        'kind': 'dwarf-fortress-crash',
        'created': now.isoformat(),
        'exitCode': code,
        'logs': {name: tail(ROOT / name) for name in LOGS},
    })
