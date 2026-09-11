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
from contextlib import suppress
import grp
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time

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

    # --- DFHack is on the agent's PATH -------------------------------------
    #
    # AGENT.md says `dfhack-run ls`, and the binary lives in /opt/df. A turn
    # reaches the agent through sudo, whose secure_path REPLACES the PATH it is
    # given -- so the PATH that matters is sudo's, read out of sudoers, and not
    # this process's. There is no game in this container, so "Could not connect"
    # is the proof that the name resolved and the binary ran.
    secure = re.search(r'secure_path="?([^"\n]+)', Path('/etc/sudoers').read_text())
    path = secure.group(1) if secure else ''
    result = run_as('agent', f'cd / && PATH="{path}" dfhack-run ls')
    said = result.stdout + result.stderr
    check('the agent can run dfhack-run by name, on the PATH sudo gives a turn',
          'Could not connect' in said, f'PATH={path!r}: {refused(result)}')
    check('and the locale warning it prints on every call is not passed on',
          '_S_create_c_locale' not in said, refused(result))
    # The binary's own status for "no game", not the filter's 0: a wrapper that
    # swallows it turns a crashed client into an empty answer.
    check("and its exit status is the binary's own", result.returncode == 2,
          f'rc={result.returncode}')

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

    # --- STOPPING A TURN ACROSS THE PRIVILEGE BOUNDARY ---------------------
    #
    # This is the half of the stop button that the unit tests cannot see. In
    # test_turns.py the server and the turn are ONE user, so a stopper written
    # as a plain os.killpg passes every test there. Here they are two, and it
    # does not: killpg checks permission per member and `dwarf` owns none of
    # them.
    #
    # The tree is started with `su` rather than sudo, because sudoers permits
    # `dwarf` exactly two programs and neither of them is a test fixture -- that
    # narrowness is itself asserted below. What matters is reproduced either
    # way: a process group owned by `agent`, shaped like a turn (a script that
    # starts the agent and waits on it), in its own session the way the server
    # spawns one. Whether a TERM at the TOP of the real tree orphans the agent
    # is the other half, and is asserted in test_turns.py where the tree can be
    # built for free.
    mark = 'stop-probe-xyzzy'
    probe = Path('/tmp/stop-probe.sh')
    # `sh -c ... <mark>` sets $0, so the mark lands in the child's command line
    # where `pgrep -f` can see it. `sleep 120 <mark>` is not a running process
    # at all -- sleep rejects the argument -- and this test would then pass by
    # having nothing left to kill.
    #
    # No redirection here, unlike the same fixture in test_turns.py: nothing in
    # this file reads the probe's output or waits on its pipes, so what the
    # grandchild inherits cannot change the answer. There it can, and does.
    probe.write_text('#!/bin/sh\n' f'sh -c "sleep 120" {mark} &\n' 'wait\n')
    probe.chmod(0o755)
    os.chown(probe, agent.pw_uid, harness_gid)

    def probe_pids():
        found = subprocess.run(['pgrep', '-f', mark], capture_output=True, text=True)
        return found.stdout.split()

    # setsid: the server spawns a turn with start_new_session=True, and that is
    # what gives it a process group of its own to be stopped by.
    started = subprocess.Popen(['setsid', 'su', '-s', '/bin/sh', 'agent', '-c', str(probe)])
    for _ in range(40):
        if probe_pids():
            break
        time.sleep(0.1)
    pids = probe_pids()
    # A LIVE FIXTURE IS A PRECONDITION, not a nicety: every assertion below is
    # about something dying, and all of them pass trivially against a tree that
    # never started. This check is what stops the rest from being unfalsifiable.
    check('the stop fixture is running as the agent',
          bool(pids) and pwd.getpwuid(os.stat(f'/proc/{pids[0]}').st_uid).pw_name == 'agent',
          f'{len(pids)} process(es)')
    pgid = subprocess.run(['ps', '-o', 'pgid=', '-p', pids[0]],
                          capture_output=True, text=True).stdout.strip() if pids else ''

    # 1. The boundary is real -- without this the sudoers rule is pointless.
    direct = run_as('dwarf', f'kill -TERM -{pgid}') if pgid else None
    check('the server cannot signal the turn it spawned',
          bool(pgid) and direct.returncode != 0 and bool(probe_pids()),
          refused(direct) if direct else 'no pgid')

    # 2. and 3. The shipped stopper, through the real sudoers rule, as the
    # server invokes it.
    result = run_as('dwarf', f'sudo -n -u agent /app/dfkit/stop {pgid}') if pgid else None
    # AND IT SAYS SO, which is not decoration. The turn's top process is a child
    # of the server and is not reaped until the server has drained its output,
    # so for a moment after the group dies every member is still a signalable
    # zombie. A stopper that waits on `kill -0` sees those, sits out its whole
    # grace period, and then shoots and reports a group it had already stopped.
    # Exit status cannot tell that apart -- both are 0 -- so the sentence is the
    # only evidence, and it is checked.
    check('the shipped stopper crosses the boundary',
          bool(result) and result.returncode == 0
          and result.stdout.strip().startswith('stopped'),
          refused(result) if result else 'no pgid')
    for _ in range(40):
        if not probe_pids():
            break
        time.sleep(0.1)
    check('stopping a turn kills the agent, not just the script that ran it',
          bool(pids) and not probe_pids(),
          f'{len(probe_pids())} left' if pids else 'the fixture never ran')
    with suppress(Exception):
        started.wait(timeout=10)
    subprocess.run(['pkill', '-f', mark], capture_output=True)
    probe.unlink(missing_ok=True)

    # A pgid and nothing else. `stop` runs as `agent` with no password, so its
    # argument is its whole attack surface, and `kill` reads -1 as "every
    # process you own". The server passes one argv element and never a shell
    # line, so what is checked here is VALUES -- a shell metacharacter case
    # would only be testing this test's own quoting, which is how the first
    # draft of this check came to pass by running `id` as dwarf.
    rejected = {bad: subprocess.run(['su', '-s', '/bin/sh', 'dwarf', '-c',
                                     'sudo -n -u agent /app/dfkit/stop "$1"', '--', bad],
                                    capture_output=True, text=True).returncode
                for bad in ('-1', '0', '1', 'all', '', '12 34', '99999999999999999999')}
    check('the stopper refuses anything that is not a process group',
          all(code == 2 for code in rejected.values()),
          ', '.join(f'{k!r}->{v}' for k, v in rejected.items())[:110])

    # The rule that permits it is exactly one program, and not a shell.
    listed = run_as('dwarf', 'sudo -n -l').stdout
    check('dwarf may run the stopper and nothing new besides',
          '/app/dfkit/stop' in listed and 'NOPASSWD: ALL' not in listed,
          ' '.join(listed.split())[-110:])

    print(('\nFAILED: ' + ', '.join(fails)) if fails else '\nALL CHECKS PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
