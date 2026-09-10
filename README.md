# Cloud Fortress

Private, single-player Dwarf Fortress Classic 53.16 running in Cloudflare Containers.

Live service: https://cloud-fortress.sethtraman.workers.dev

## Play

1. Enter the access key (stored locally in the ignored `.dev.vars` file).
2. Wait. The page starts the game and connects the screen on its own — there is nothing to click.
3. Click inside the screen to use your mouse and keyboard. **⛶** goes fullscreen.
4. When you are done, just close the tab.

The chrome is one 38px bar: what the fortress is doing, when it last reached R2, **Save**, and fullscreen. Everything else appears only when it needs you — a failed backup, a dropped screen. `browser-smoke.mjs` asserts the game fills ≥95% of the viewport and that the page never scrolls.

Ten minutes after the last browser disconnects, the fortress saves itself through DFHack, uploads to R2, and shuts down. Reconnecting within that window cancels it. **Save now** takes the same checkpoint mid-game without interrupting play, and quitting DF from its own main menu still backs up as before. A game left sitting on the title screen with no fortress loaded is parked too — there is nothing to save, so there is no reason to keep billing for it.

The ten-minute grace exists because a closed tab, a suspended laptop, and a dropped connection are indistinguishable at the socket. All signed-in tabs share one game, so the countdown starts only when the last one disconnects.

You no longer need to close the tab to let the container sleep. Status polling counts as container activity, so the page stops polling once nothing can change without a click; a forgotten tab can no longer pin a container awake.

## Architecture

Browser → authenticated Worker → named Container Durable Object → aiohttp WebSocket bridge → x11vnc → Xvfb → DF.

DF loads DFHack itself through `dfhooks_dfhack.ini`, so `./dwarfort` stays the entry point and its exit code keeps its meaning. `server.py` drives the running game through `dfhack-run` on DFHack's localhost-only RPC port (5000), which is how an unattended save is possible at all: DF has no external save API, and injecting keystrokes into its modal UI could hit **Abandon Fortress** as easily as **Save**.

The container accesses its R2 binding through the private `saves.internal` outbound handler. It has no R2 credentials and no public upload route. All browser routes, including VNC, require a signed HttpOnly session cookie. The single named Durable Object ensures every connection reaches the same game.

**DF does not keep saves in its install directory.** It writes them to the XDG data directory, which the image pins to `/opt/df/userdata` via `XDG_DATA_HOME`, giving `userdata/Bay 12 Games/Dwarf Fortress/{save,mods,data/installed_mods}`. Archiving `/opt/df/save` instead produces a perfectly valid snapshot of an empty folder and reports success — this shipped, and every backup was hollow until it was caught. `saves.backup()` now refuses to publish a snapshot with no save data, and `test_integration.py` asserts the backed-up paths against a **real running DF** rather than against our own constant, because a unit test that builds fixtures from the same constant cannot catch a wrong one.

Manifests carry a `layout` field. A snapshot without it predates this fix, cannot contain a fortress, and is ignored on restore rather than blocking startup.

R2 keys are under `classic-53.16/<container-id>/`. Save archives cover DF's real save directories, `prefs/`, and `harness/` — the fortress anchor and the other state the control surface keeps. That last one is archived because none of it is reconstructible and both ways of losing it are quiet: without the anchor the fortress forgets where its entrance is, and without the report cursor every past event is announced again as news. Each archive is split into 16 MiB objects with SHA-256 checksums. A snapshot manifest is uploaded after all parts, and `latest.json` is updated last. Earlier snapshots remain available. No automatic retention policy deletes backups.

## Save guarantees and limits

- Every snapshot is a **complete DF save**, whether written by a normal exit or by a DFHack `quicksave`. The manifest records which, and the footer shows it.
- A snapshot is never published when there is no save data on disk. "Backed up to R2" cannot appear over an empty archive.
- An unattended save is **verified before it is trusted**: DF must clear its autosave request and stop writing to `save/` before the archive is built. If that cannot be confirmed, DF is left running and the container is held rather than shut down. The fortress is never traded for a cheaper bill.
- Startup restores the most recent complete snapshot before allowing DF to start.
- Failed backup uploads preserve the previous restore point and show a retry button.
- Failed restores prevent launching DF over missing or corrupt saves.
- After a crash, the save files on disk can be uploaded from the UI with **Back up crash state**. Restoring an *older* snapshot still requires operator intervention.
- A platform crash, forced stop, or deployment mid-play can still lose progress since the last snapshot, because RAM is not checkpointed. Press **Save now** before deploying updates.
- Idle containers stop once nothing on disk is missing from R2. A container holding unbacked progress is held for roughly an hour so a retry or a person can resolve it, then stopped — an unbounded hold is an unbounded bill for data nobody may collect.
- This version streams the display and input; it does not stream audio.
- All signed-in tabs share control of one game. This is not a multi-user hosting service.
- Backups are version-specific. **DFHack is version-locked to DF** — bump both together in the Dockerfile, or DF will not start.

## Develop and deploy

Requires Node.js, Docker, an authenticated Wrangler, and a Cloudflare account with Containers/R2 enabled.

```sh
npm ci
npm run types
npm run check
docker build -t cloud-fortress:local .
docker run --rm cloud-fortress:local python3 /app/test_saves.py
npm run dev
```

`test_saves.py` covers chunking, checksums and commit-last publishing in isolation. `test_turns.py` covers the park lifecycle — what keeps a container alive and what lets it go — with DF and HTTP stubbed out; run either with `docker run --rm cloud-fortress:local python3 /app/test_turns.py`. `test_integration.py` runs the server against a real DF + DFHack process and a stub R2, and is the check that matters after a version bump:

```sh
docker run --rm -e SAVE_URL=http://127.0.0.1:8090 -e PARK_GRACE=2 \
  -v "$PWD/scripts/local-container.py:/harness.py:ro" cloud-fortress:local \
  bash -c 'python3 /harness.py & sleep 1; python3 /app/test_integration.py'
```

Neither test loads a fortress. A third one does:

```sh
docker run --rm -e SAVE_URL=http://127.0.0.1:8090 \
  -v /path/to/fixture.tar.gz:/fixture.tar.gz:ro cloud-fortress:local \
  python3 /app/test_fortress.py
```

`test_fortress.py` restores a **fixture save** and drives DFHack's `loadstep` through the title screen to reach a loaded fortress, which is the only way to test anything that needs a map: DF has no headless worldgen or embark, so a fortress has to be restored rather than made. It then checks that the verbs answer from the live fort, that `quicksave` completes **with a fortress loaded**, and that a backup-and-restore round trip brings the fortress anchor back unchanged. It fails loudly without a fixture rather than skipping.

### Not covered by automated tests

DF still has no headless world generation or embark, so no test here *creates* a fortress — `test_fortress.py` restores one instead, which covers everything that needed a loaded map. The `quicksave` path with a fortress loaded is now tested, so the play-test this section used to demand is no longer the only evidence.

What remains untested is the part with a person in it: that closing the last tab parks a **real** fortress and produces a snapshot that restores, end to end through the deployed service. `dfhack.py` fails closed if that misbehaves — an unconfirmed save leaves DF running rather than shutting it down — and the round trip is covered against a fixture, but neither is the same as watching it happen once.

The latest Wrangler local outbound proxy timed out on this machine. The standalone Docker harness in `scripts/local-container.py` was used to test DF separately; the deployed Cloudflare outbound handler was verified through the live service's successful initial R2 lookup.

For a new account, create the bucket named in `wrangler.jsonc`, deploy with `npm run deploy`, and set `ACCESS_TOKEN` with `npx wrangler secret put ACCESS_TOKEN`. Without that secret, the service returns 503 and never opens the game.

`scripts/browser-smoke.mjs` tests login, game startup, and noVNC connection with local Chromium. Set `TEST_ORIGIN` to target a deployment. Do not run this against a game someone is playing. The access key is read from `.dev.vars` and is not logged.

## References

- [Cloudflare Containers WebSockets](https://developers.cloudflare.com/containers/examples/websocket/)
- [Container bindings and outbound handlers](https://developers.cloudflare.com/containers/configuration/workers-connections/)
- [Container lifecycle API](https://developers.cloudflare.com/containers/reference/container-class/)
- [DF Classic official download](https://bay12games.com/dwarves/index.html)

DF remains the property of Bay 12 Games. The image downloads the official Classic archive and preserves its included licenses.
