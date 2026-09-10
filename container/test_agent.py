"""The boundary between the agent and the harness it is not allowed to edit.

There are two users in this image on purpose. DF runs as `dwarf`; the model runs
as `agent`; they share the `harness` group and one directory. The reason is on
record: given nowhere to put a throwaway script, an agent wrote 23 of them into
dfhack-config/scripts/ in 23 minutes and edited a harness script in place, and
every one of them became an invokable DFHack command the next turn inherited.

None of that is visible at runtime. A blanket `chown` or a missing umask makes
the boundary silently absent, or the shared directory silently one-sided, and
the game keeps working either way -- until a turn cannot update the anchor, or a
turn rewrites a verb. So it is asserted here, from both sides.

This test calls no model. It runs no turn, spends no credit and needs no key;
everything below is about who may write what.

It runs as ROOT, which neither principal is, so that it can act as either one
and so that a refusal is a refusal by the filesystem rather than by sudo:

  docker run --rm --user root cloud-fortress:local python3 /app/test_agent.py
"""
import grp
import os
from pathlib import Path
import pwd
import subprocess
import sys

fails = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  -- {detail}' if detail else ''), flush=True)
    if not ok:
        fails.append(name)


def run_as(user, script, timeout=60):
    """Run a shell line as one of the two principals. `su` and not `sudo`: sudo
    here is deliberately narrowed to the turn script, and a test that borrowed
    it would be testing sudoers rather than the filesystem."""
    return subprocess.run(['su', '-s', '/bin/sh', user, '-c', script],
                          capture_output=True, text=True, timeout=timeout)


def refused(result):
    return (result.stderr or result.stdout).strip().splitlines()[-1][:110] if (
        result.stderr or result.stdout).strip() else f'rc={result.returncode}'


def main():
    if os.getuid() != 0:
        print('This test must run as root (--user root); it needs to act as both '
              'principals. Refusing rather than checking half of it.', flush=True)
        return 2

    # --- the principals exist and are distinct -----------------------------
    try:
        dwarf, agent = pwd.getpwnam('dwarf'), pwd.getpwnam('agent')
        harness_gid = grp.getgrnam('harness').gr_gid
    except KeyError as error:
        check('the image defines dwarf, agent and the harness group', False, repr(error))
        print('\nFAILED: nothing else can be meaningfully checked.', flush=True)
        return 1
    check('the image defines dwarf, agent and the harness group', True,
          f'dwarf={dwarf.pw_uid} agent={agent.pw_uid} harness={harness_gid}')
    check('the agent is not the game', dwarf.pw_uid != agent.pw_uid)

    members = set(grp.getgrgid(harness_gid).gr_mem)
    check('both principals are in the harness group', {'dwarf', 'agent'} <= members,
          f'members={sorted(members)}')

    # --- the harness is read-only to the agent -----------------------------
    for path in ('/app/dfkit/dfk', '/app/dfkit/play', '/app/AGENT.md',
                 '/app/pi-ext/harness.ts',
                 '/opt/df/dfhack-config/scripts/dfkit/util.lua'):
        result = run_as('agent', f'echo tampered > {path} && echo WROTE')
        check(f'the agent cannot overwrite {path}', 'WROTE' not in result.stdout,
              refused(result))

    for path in ('/app/dfkit/scratch.lua',
                 '/opt/df/dfhack-config/scripts/dfkit/scratch.lua'):
        result = run_as('agent', f'echo new > {path} && echo WROTE')
        check(f'the agent cannot add a script at {path}', 'WROTE' not in result.stdout,
              refused(result))

    # The directory itself, not just its contents: write on a directory is
    # permission to unlink what is inside it whoever owns those files. This is
    # the exact hole that ownership alone left open at /opt, and it is why the
    # agent had to become a second uid rather than a second set of file modes.
    result = run_as('agent', 'mv /opt/df/dfhack-config/scripts /tmp/stolen && echo MOVED')
    check('the agent cannot move the script directory out from under DFHack',
          'MOVED' not in result.stdout, refused(result))

    # --- sudo reaches the agent, and only for the turn ---------------------
    result = run_as('dwarf', 'sudo -n -u agent /app/dfkit/play 2>&1; true')
    check('the game may run the turn script as the agent without a password',
          'usage: play' in result.stdout, refused(result))

    # If this rule were wide, `sudo -u agent sh` would hand the agent's identity
    # to anything that asked, and the shared harness directory along with it.
    result = run_as('dwarf', 'sudo -n -u agent /bin/sh -c "echo REACHED"')
    check('sudo grants nothing but the turn script', 'REACHED' not in result.stdout,
          refused(result))

    # --- the shared directory is genuinely shared --------------------------
    #
    # The failure this catches is not "the agent cannot write here" -- it is
    # "the agent can CREATE here and then neither side can touch the other's
    # files", which looks correct on the first turn and breaks on the second.
    harness = Path(os.environ.get('DFK_HARNESS', '/opt/df/harness'))
    stat = harness.stat()
    check('the harness directory is setgid to the shared group',
          stat.st_gid == harness_gid and bool(stat.st_mode & 0o2000), oct(stat.st_mode))

    # State is per-fortress now (EXECUTIVE-CORE.md 11.6), and that adds a level
    # nobody owns in advance: `forts/<key>/` is created by whichever principal
    # gets there first -- root at migration, the game through DFHack's
    # mkdir_recursive, or the agent through `play`'s mkdir -p. Neither of the
    # last two passes a mode, so whether the OTHER principal can write inside
    # afterwards rests entirely on the parent being setgid and both umasks being
    # 002. Both crossings are checked below, in both orders, because getting one
    # right and the other wrong looks identical until the second turn.
    fort = harness / 'forts' / '1-2-3'

    # Both sides write with umask 002, as server.py and play do.
    result = run_as('dwarf', f'umask 002; mkdir -p {fort}/state && '
                             f'echo 12,34,56 > {fort}/state/probe-anchor && echo OK')
    check('the game can create its fortress directory and write state',
          'OK' in result.stdout, refused(result))
    mode = fort.stat().st_mode
    check('a fortress directory the GAME made is setgid and group-writable',
          fort.stat().st_gid == harness_gid and mode & 0o2070 == 0o2070, oct(mode))
    result = run_as('agent', f'echo 78,90,12 > {fort}/state/probe-anchor && echo OK')
    check('the agent can update a file the game wrote', 'OK' in result.stdout,
          refused(result))
    # The other crossing: the AGENT creates a fortress directory (which is what
    # `play` does on the first turn of a fortress) and the game writes into it.
    other = harness / 'forts' / '4-5-6'
    result = run_as('agent', f'umask 002; mkdir -p {other}/sessions && echo OK')
    check('the agent can create a fortress directory', 'OK' in result.stdout,
          refused(result))
    result = run_as('dwarf', f'umask 002; echo 12,34,56 > {other}/sessions/probe && echo OK')
    check('the game can write into a fortress directory the agent made',
          'OK' in result.stdout, refused(result))

    result = run_as('agent', f'umask 002; echo filed > {harness}/probe-report && echo OK')
    check('the agent can write into the harness directory', 'OK' in result.stdout,
          refused(result))
    result = run_as('dwarf', f'echo answered >> {harness}/probe-report && echo OK')
    check('the game can update a file the agent wrote', 'OK' in result.stdout,
          refused(result))

    for leftover in (fort / 'state' / 'probe-anchor', harness / 'probe-report',
                     other / 'sessions' / 'probe'):
        leftover.unlink(missing_ok=True)

    # --- the turn refuses to run without a key -----------------------------
    #
    # Not "does the agent play" -- that costs money and needs a model. Only that
    # a turn with no key stops and SAYS so on the way out. A turn that dies
    # quietly reads to the caller exactly like a turn that did nothing on
    # purpose, and this harness has been bitten by that difference before.
    #
    # Seed more sessions and scratch directories than the turn is allowed to
    # keep, first. Housekeeping runs before the key check on purpose, so this
    # one no-model turn exercises both.
    sessions, scratch = fort / 'sessions', fort / 'scratch'
    run_as('dwarf', f'umask 002; mkdir -p {sessions} {scratch} && '
                    f'for i in $(seq -w 1 25); do '
                    f'  touch {sessions}/seed-$i.jsonl; mkdir -p {scratch}/seed-$i; done')

    # A PIN, because there is no game in this container to ask which fortress is
    # loaded -- and written the way the server writes it, as `dwarf` under umask
    # 002, rather than handed to the script some other way. It used to be
    # PLAY_FORT in the environment; that was a second copy of a fact the server
    # already writes here, so the environment variable is gone and this is now
    # the only way to tell a turn which fortress it belongs to
    # (EXECUTIVE-CORE.md 11.6).
    pin = harness / '.pin'
    run_as('dwarf', f"umask 002; printf 'key=1-2-3\\nsession=probe\\n' > {pin}")
    check('the pin the server would write is readable by the turn user',
          run_as('agent', f'cat {pin}').returncode == 0, str(pin))
    result = run_as('dwarf', 'OPENROUTER_KEYFILE=/opt/df/secrets/definitely-absent '
                             '/app/dfkit/play "dig us a dining hall"')
    check('a turn with no key fails', result.returncode != 0, f'rc={result.returncode}')
    check('a turn with no key says the turn did not run',
          'did NOT run' in result.stderr, refused(result))
    # Naming the file it could not read is what makes this test mean anything:
    # sudoers passes OPENROUTER_KEYFILE through by env_keep, and if it did NOT,
    # `play` would fall back to the real path -- also absent in this container --
    # and print the same last line. The path in the message discriminates.
    check('sudo passes the environment the turn script is given',
          'definitely-absent' in result.stderr, refused(result))

    kept = sorted(p.stem for p in sessions.glob('*.jsonl'))
    check('a turn prunes old sessions to the last 20', len(kept) == 20, f'{len(kept)} left')
    check('a turn prunes the OLDEST sessions', 'seed-01' not in kept and 'seed-25' in kept,
          ', '.join(kept[:3]))
    dirs = sorted(p.name for p in scratch.iterdir() if p.is_dir())
    check('a turn prunes old scratch directories', len(dirs) == 20, f'{len(dirs)} left')
    # ...and it pruned THIS fortress's, not every fortress's. Global pruning is
    # what makes a busy fortress evict a quiet one's history (11.6).
    check('pruning did not reach into another fortress',
          (other / 'sessions').is_dir(), str(other))

    # A turn with no fortress and no pin must stop, and say which of the two
    # reasons it stopped for. Before this it would have run against whichever
    # directory the flat layout handed it.
    pin.unlink(missing_ok=True)
    result = run_as('dwarf', 'OPENROUTER_KEYFILE=/opt/df/secrets/definitely-absent '
                             '/app/dfkit/play "dig us a dining hall"')
    check('a turn with no fortress refuses, and not for want of a key',
          result.returncode != 0 and 'no fortress is loaded' in result.stderr
          and 'did NOT run' in result.stderr, refused(result))

    print(('\nFAILED: ' + ', '.join(fails)) if fails else '\nALL CHECKS PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
