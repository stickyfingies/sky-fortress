#!/bin/bash
# check.sh [0|1|2|3|all] - everything this repo knows how to verify, in tiers.
#
# The recipes were all in the README, each a different eight-line `docker run`,
# and nobody was going to type them. What actually got run before a deploy was
# `tsc --noEmit`, which is how a container that could not open its port reached
# production with a green suite behind it.
#
# The tiers are the source harness's, and they are about COST, not importance:
#
#   0  no Docker            types
#   1  Docker, no game      the image boots and the logic holds
#   2  Docker + a real DF   the fortress verbs, against a restored fixture
#   3  a browser, or money  opt-in only
#
# Two rules, both learned the hard way. A tier that was ASKED FOR and cannot run
# fails; it does not skip, because a skip prints in the same green as a pass and
# reads like one. And a tier that ran nothing at all fails, because a check that
# examines nothing always passes.
set -uo pipefail
cd "$(dirname "$0")/.."
IMAGE=${IMAGE:-cloud-fortress:local}
FIXTURE_DIR=${FIXTURE_DIR:-/opt/fixtures}
FIXTURE=${FIXTURE:-$(ls "$FIXTURE_DIR"/*.tar.gz 2>/dev/null | head -1)}
CONTAINERS=''

bold() { printf '\n\033[1m%s\033[0m\n' "$1"; }
ran=0; failed=0; tier_ran=0
step() {   # step <what it proves> <command...>
    local name="$1"; shift
    printf '\n\033[36m--\033[0m %s\n' "$name"
    ran=$((ran+1)); tier_ran=$((tier_ran+1))
    if "$@"; then
        printf '   \033[32mok\033[0m  %s\n' "$name"
        return 0
    fi
    printf '   \033[31mFAILED\033[0m  %s\n' "$name"
    failed=$((failed+1))
    return 1
}
missing() {  # a prerequisite a REQUESTED tier cannot do without
    printf '\n   \033[31mCANNOT RUN\033[0m  %s\n' "$1"
    ran=$((ran+1)); tier_ran=$((tier_ran+1)); failed=$((failed+1))
}
disposable() {  # remember a container so the trap gets it whatever happens
    CONTAINERS="$CONTAINERS $1"
    docker rm -f "$1" >/dev/null 2>&1
}
cleanup() { [ -n "$CONTAINERS" ] && docker rm -f $CONTAINERS >/dev/null 2>&1; return 0; }
trap cleanup EXIT INT TERM

# The image's own unit tests, each in a throwaway container.
in_image() { docker run --rm "$@"; }

# Every tier that touches Docker builds first, and only the first one does.
# Otherwise `check.sh 2` on its own tests whatever image happened to be lying
# around -- which is a suite passing against code that is not the code.
# A FAILED build must stop the tier, not merely be counted: everything after it
# would run against whatever image was lying around from last time, and those
# results are noise wearing the colours of a verdict.
built=0
ensure_image() {
    [ "$built" = 1 ] && return 0
    [ "$built" = 2 ] && return 1
    if step "the image builds" docker build -q -t "$IMAGE" .; then built=1; return 0; fi
    built=2; return 1
}

tier0() {
    bold "Tier 0 - types (no Docker)"
    step "the Worker compiles" npx tsc --noEmit
    # The Worker keeps its own copy of the manifest and the icons so that an
    # unauthenticated fetch never wakes a container. Two copies drift silently.
    step "the Worker's PWA assets match the container's" node scripts/check-pwa-sync.mjs
    # The agent reads `dfk help` every turn and believes it. It listed thirteen
    # verbs that left with the multi-fortress lifecycle and never dispatched.
    step "dfk advertises exactly the verbs it dispatches" node scripts/check-verbs.mjs
}

tier1() {
    bold "Tier 1 - the image boots and the logic holds (no game)"
    ensure_image || return 1
    # THE deploy check. `/run` is a fresh tmpfs in the deployed runtime, so a
    # directory the Dockerfile made there at build time is absent at run time -
    # which took the service down with every local test green.
    step "the container opens its port on a runtime filesystem" scripts/boot-check.sh "$IMAGE"
    step "R2 chunking, checksums and commit-last publishing" \
        in_image "$IMAGE" python3 /app/test_saves.py
    step "the park lifecycle and the turn runner" \
        in_image "$IMAGE" python3 /app/test_turns.py
    step "wait_for_save's state machine" \
        in_image "$IMAGE" python3 /app/test_dfhack.py
    # As root, which neither principal is, so a refusal is the filesystem's and
    # not sudo's.
    step "the line between the agent and the harness" \
        in_image --user root "$IMAGE" python3 /app/test_agent.py
    # As `agent`, which is who reads the docs; the image's default user is the
    # game. No fortress and no running game: both verbs are documentation, and
    # that they answer without one is part of what is checked.
    step "the agent can find DFHack's manual and the game wiki, and is told what this build lacks" \
        in_image --user agent "$IMAGE" python3 /app/test_docs.py
}

tier2() {
    bold "Tier 2 - against a real DF (needs a fixture save)"
    ensure_image || return 1
    # The server, DF and DFHack together, with a stub R2 and a stub agent. No
    # fortress: this is the one that matters after a version bump.
    step "the server against a real DF, over real HTTP" \
        docker run --rm -e SAVE_URL=http://127.0.0.1:8090 -e DIAGNOSTICS_URL=http://127.0.0.1:8090 -e PARK_GRACE=2 -e PLAY_BIN=/bin/echo \
            -v "$PWD/scripts/local-container.py:/harness.py:ro" "$IMAGE" bash -c '
                python3 /harness.py &
                # Wait for the stub R2 rather than sleeping at it: a fixed sleep
                # is a flake that gets blamed on whatever changed last.
                for _ in $(seq 1 40); do
                    python3 -c "import socket,sys
sys.exit(0 if socket.socket().connect_ex((\"127.0.0.1\",8090))==0 else 1)" && break
                    sleep 0.5
                done
                python3 /app/test_integration.py'

    if [ -z "$FIXTURE" ] || [ ! -f "$FIXTURE" ]; then
        missing "tier 2 needs a fixture save; set FIXTURE=/path/to/save.tar.gz (looked in $FIXTURE_DIR)"
        return
    fi
    # A fortress, restored and loaded. Detached rather than `docker run --rm`,
    # because doctor has to look at the fortress AFTER the test has restored it,
    # as root, which the test itself must not be.
    local box=sf-check-fortress
    disposable "$box"
    if ! docker run -d --name "$box" -e SAVE_URL=http://127.0.0.1:8090 -e DIAGNOSTICS_URL=http://127.0.0.1:8090 \
            -v "$FIXTURE:/fixture.tar.gz:ro" "$IMAGE" sleep 3600 >/dev/null; then
        missing "could not start the fortress container"
        return
    fi
    step "the verbs, the clock and the round trip against a loaded fortress" \
        docker exec "$box" python3 /app/test_fortress.py
    # As `agent`, because that is who calls them. The check above runs as the
    # game, and `dig` and `build` refused in every turn with it green: they wrote
    # into a directory the game owns and the agent cannot write. umask as `play`
    # sets it, so what the agent leaves in harness/ is what a turn would leave.
    step "the verbs that change the fortress work for the agent that calls them" \
        docker exec --user agent "$box" sh -c 'umask 002; exec python3 /app/test_agent_verbs.py'
    # Its own container: it leaves the fortress, which is the one thing the
    # fixture container above must still have when doctor looks at it.
    local switch=sf-check-switch
    disposable "$switch"
    if ! docker run -d --name "$switch" -e SAVE_URL=http://127.0.0.1:8090 -e DIAGNOSTICS_URL=http://127.0.0.1:8090 \
            -v "$FIXTURE:/fixture.tar.gz:ro" "$IMAGE" sleep 3600 >/dev/null; then
        missing "could not start the switch container"
    else
        step "a fortress can be left and returned to without restarting DF" \
            docker exec "$switch" python3 /app/test_switch.py
    fi
    docker rm -f "$switch" >/dev/null 2>&1
    # Last, and on purpose: this is the state a container is actually in when a
    # player reaches it - a fortress restored out of R2 by a process that is not
    # the one that will play it.
    step "the rig is healthy after a restore" \
        docker exec --user root "$box" /app/dfkit/doctor
}

tier3() {
    bold "Tier 3 - a browser, or money (opt-in)"
    ensure_image || return 1
    local box=sf-check-ui
    disposable "$box"
    if ! docker run -d --name "$box" -p 8099:8080 -e SAVE_URL=http://127.0.0.1:8090 -e DIAGNOSTICS_URL=http://127.0.0.1:8090 \
            -e PLAY_BIN=/bin/echo -v "$PWD/scripts/local-container.py:/harness.py:ro" \
            "$IMAGE" python3 /harness.py >/dev/null; then
        missing "could not start the UI container"
    else
        # SMOKE_BOX is what lets the phone checks ask DF whether a tap landed.
        # Without it they are skipped, and a tap that does nothing looks exactly
        # like a tap that worked from the page's side.
        step "login, the screen, the tab split, a turn, the manifest and a thumb" \
            env SMOKE_TURN=1 DIRECT_CONTAINER=1 TEST_ORIGIN=http://localhost:8099 \
                SMOKE_BOX="$box" node scripts/browser-smoke.mjs
    fi
    docker rm -f "$box" >/dev/null 2>&1

    # The only test that spends money, and it is not run unless it is named.
    if [ "${PLAY_LIVE:-}" != 1 ]; then
        printf '\n   \033[33mnot run\033[0m  a real model turn (PLAY_LIVE=1 with LIVE_KEY=<path> to run; it costs money)\n'
        return
    fi
    if [ -z "${LIVE_KEY:-}" ] || [ ! -f "${LIVE_KEY:-}" ]; then
        missing "PLAY_LIVE=1 was asked for but LIVE_KEY does not name a key file"
        return
    fi
    if [ -z "$FIXTURE" ] || [ ! -f "$FIXTURE" ]; then
        missing "a live turn needs a fixture save; set FIXTURE=/path/to/save.tar.gz"
        return
    fi
    step "an English instruction reaching a real model and changing the fortress" \
        docker run --rm -e PLAY_LIVE=1 -v "$FIXTURE:/fixture.tar.gz:ro" \
            -v "$LIVE_KEY:/live-key:ro" "$IMAGE" python3 /app/test_live.py
}

want=${1:-default}
case "$want" in
    0)       tier0 ;;
    1)       tier1 ;;
    2)       tier2 ;;
    3)       tier3 ;;
    default) tier0; tier1 ;;
    all)     tier0; tier1; tier2; tier3 ;;
    *)       echo "usage: scripts/check.sh [0|1|2|3|default|all]" >&2; exit 2 ;;
esac

# A run that examined nothing is not a pass.
if [ "$tier_ran" -eq 0 ]; then
    printf '\n\033[31mNOTHING RAN\033[0m - "%s" selected no checks at all.\n' "$want"
    exit 1
fi
printf '\n%d check(s) run, %d failed\n' "$ran" "$failed"
[ "$failed" -eq 0 ] || exit 1
echo 'ALL CHECKS PASSED'
