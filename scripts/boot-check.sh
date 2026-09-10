#!/bin/sh
# Does the image still open its port when the RUNTIME's filesystem is not the
# IMAGE's?
#
# This exists because of a deploy that failed for that exact reason and could
# not have failed locally. `/run` is a fresh tmpfs in the deployed runtime, so a
# directory the Dockerfile creates there at build time is simply absent at run
# time, and the game's unprivileged user cannot create it. Placing the API key
# threw PermissionError out of aiohttp's startup, the server never listened, and
# the platform reported only "crashed while checking for ports" -- with every
# test on this machine green, because here /run is whatever the image put there.
#
# So: boot it the way the platform does, with a key present (the condition that
# triggered it) and nothing else, and require an answer on the port.
#
#   scripts/boot-check.sh [image]
set -eu
image=${1:-cloud-fortress:local}

# --tmpfs /run and /tmp: empty, root-owned, exactly like a fresh mount.
# SAVE_URL points nowhere on purpose -- the restore must fail without stopping
# the server, which is its own long-standing invariant.
output=$(docker run --rm --tmpfs /run --tmpfs /tmp \
    -e OPENROUTER_API_KEY=sk-boot-check-not-a-real-key \
    -e SAVE_URL=http://127.0.0.1:9 \
    "$image" sh -c '
        python3 /app/server.py 2>&1 | grep -viE "keysym|xkbcomp" &
        for i in $(seq 1 60); do
            if python3 -c "
import urllib.request,sys
try: sys.exit(0 if urllib.request.urlopen(\"http://127.0.0.1:8080/api/status\",timeout=2).status==200 else 1)
except Exception: sys.exit(1)"; then echo BOOT-CHECK-PORT-OPEN; exit 0; fi
            sleep 1
        done
        echo BOOT-CHECK-NO-PORT; exit 1' 2>&1) || true

echo "$output" | tail -25
if echo "$output" | grep -q BOOT-CHECK-PORT-OPEN; then
    # It must also have SAID that the key went astray if it did, rather than
    # coming up quietly broken.
    echo "$output" | grep -q 'Could not place the API key' \
        && echo 'NOTE: the key could not be placed; turns would refuse (server still up)'
    echo 'BOOT CHECK PASSED: the port opened on a runtime filesystem'
    exit 0
fi
echo 'BOOT CHECK FAILED: the container never opened port 8080'
exit 1
