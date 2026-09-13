"""The two documentations the agent reads, and the one lie they could tell.

DFHack ships its manual inside this image and documents tools it does not
build: 50 of the 273 tool pages are tagged `unavailable`, and labormanager's
page reads exactly like autofarm's while no labormanager.plug.so exists here.
An agent that reads such a page and runs the tool gets nothing back, with
nothing to say the manual was describing a different build. So `dfk doc` is
required here to answer availability from the FILESYSTEM, and to say so out
loud on the page of a tool this image does not have.

The game wiki is the other half: 40 cached pages of how the game itself works,
which DFHack's manual never covers, plus the attribution its licence requires.

Runs as `agent`, which is who calls these verbs, and needs NO fortress and no
running game -- both verbs are documentation and are exempt from the fortress
gate. That they work with no game loaded is itself part of what this checks:

  docker run --rm --user agent cloud-fortress:local python3 /app/test_docs.py
"""
import subprocess
import sys

fails = []


def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  -- {detail}' if detail else ''), flush=True)
    if not ok:
        fails.append(name)


def dfk(*args, timeout=60):
    return subprocess.run(['dfk', *args], capture_output=True, text=True, timeout=timeout)


def brief(result, n=110):
    return ' '.join((result.stdout + result.stderr).split())[:n]


def main():
    # --- DFHack's manual ---------------------------------------------------
    r = dfk('doc', 'autofarm')
    check('`dfk doc autofarm` gives the page for a tool this build has',
          r.returncode == 0 and 'IN THIS BUILD' in r.stdout
          and 'autofarm.plug.so' in r.stdout and 'Automatically manage farm crop' in r.stdout,
          brief(r))
    check('and it quotes the tool\'s tags', 'TAGS: fort' in r.stdout, brief(r))

    # The case this verb exists for.
    r = dfk('doc', 'labormanager')
    check('`dfk doc labormanager` says plainly that this build does not have it',
          r.returncode == 0 and 'NOT IN THIS BUILD' in r.stdout
          and 'unavailable' in r.stdout and 'Running it will fail' in r.stdout,
          brief(r))
    check('and it still shows the page rather than hiding it',
          'derived from autolabor' in r.stdout, brief(r))

    # A script, not a plugin: the other branch of the availability check.
    r = dfk('doc', 'unforbid')
    check('`dfk doc unforbid` finds a tool that ships as a script',
          r.returncode == 0 and 'IN THIS BUILD: script' in r.stdout and '.lua' in r.stdout,
          brief(r))

    r = dfk('doc', 'no-such-tool-at-all')
    check('`dfk doc` on a name that is not there refuses',
          r.returncode == 1 and 'No DFHack tool page' in r.stderr, brief(r))

    # A loose match must never be served as though it were the page asked for.
    r = dfk('doc', 'labor')
    check('`dfk doc labor` offers the candidates instead of guessing one',
          r.returncode == 1 and 'named exactly' in r.stderr
          and 'autolabor' in r.stderr and 'labormanager' in r.stderr, brief(r))

    r = dfk('doc', '-s', 'farm plot')
    check('`dfk doc -s` searches the manual', r.returncode == 0 and r.stdout.strip() != '',
          brief(r))
    check('and the changelog does not drown the results',
          'NEWS' not in r.stdout, brief(r))

    r = dfk('doc', '-s')
    check('`dfk doc -s` with no phrase is refused with usage',
          r.returncode == 2 and 'usage:' in r.stderr, brief(r))

    r = dfk('doc')
    check('`dfk doc` alone says what it is and how to ask',
          r.returncode == 0 and 'tool pages' in r.stdout and 'dfk doc -s' in r.stdout,
          brief(r))

    # --- the game wiki -----------------------------------------------------
    r = dfk('wiki')
    check('`dfk wiki` lists the cached pages',
          r.returncode == 0 and 'Farming' in r.stdout and 'Strange mood' in r.stdout,
          brief(r))
    pages = [ln.strip() for ln in r.stdout.splitlines() if ln.startswith('  ') and '-s' not in ln]
    check('and the whole cache came through the build', len(pages) >= 40, f'{len(pages)} page(s)')

    r = dfk('wiki', 'Farming')
    check('`dfk wiki Farming` gives the page',
          r.returncode == 0 and 'farm plot' in r.stdout.lower(), brief(r))
    # Attribution is a licence term for this content, not a courtesy.
    check('and it credits the wiki, as MIT + GFDL require',
          'dwarffortresswiki.org' in r.stdout and 'GFDL' in r.stdout,
          brief(r, 160)[-110:])

    r = dfk('wiki', 'strange mood')
    check('a topic can be asked for in words', r.returncode == 0 and 'mood' in r.stdout.lower(),
          brief(r))

    r = dfk('wiki', 'no-such-page-at-all')
    check('`dfk wiki` on a page that is not cached refuses',
          r.returncode == 1 and 'No cached wiki page' in r.stderr, brief(r))
    # The host's copy offers `-f` to fetch a missing page. This container cannot
    # reach the wiki, so offering it would be sending the agent at a dead end.
    check('and does not offer a fetch this container cannot do',
          '-f' not in r.stdout + r.stderr, brief(r))

    r = dfk('wiki', '-s', 'plump helmet')
    check('`dfk wiki -s` searches the pages', r.returncode == 0 and r.stdout.strip() != '',
          brief(r))

    print(('\nFAILED: ' + ', '.join(fails)) if fails else '\nALL CHECKS PASSED', flush=True)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
