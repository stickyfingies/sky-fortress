# Cloud Fortress

Private, single-player Dwarf Fortress Classic 53.16 running in Cloudflare Containers.

Live service: https://cloud-fortress.sethtraman.workers.dev

## Play

1. Enter the access key (stored locally in the ignored `.dev.vars` file).
2. Wait. The page starts the game and connects the screen on its own — there is nothing to click.
3. Click inside the screen to use your mouse and keyboard. **⛶** goes fullscreen.
4. When you are done, just close the tab.

The chrome is one 38px bar: two tabs, what the fortress is doing, when it last reached R2, **Save**, and fullscreen. Everything else appears only when it needs you — a failed backup, a dropped screen. **Fortress** is the game itself; **Agent** is where you tell the agent what to do and watch it work. Switching tabs does not touch the screen connection or resize its canvas, so the game is exactly where you left it — and a dot on the Agent tab means a turn is running while you are looking at the fortress. `browser-smoke.mjs` asserts the game fills ≥95% of the viewport, that the page never scrolls, and that a round trip through the Agent tab leaves the canvas the same size and the viewer still connected.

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

## Agent turns

`POST /api/turn` with `{"instruction": "dig us a dining hall"}` hands the fortress to the agent for one turn. It returns as soon as the turn is claimed and spawned, not when it finishes — a turn runs for minutes, and nothing between the browser and the container will hold a request open that long. `GET /api/turns` lists the recent turn records and `GET /api/turns/<id>/log` is the live tail of one.

**One turn at a time.** The claim and the spawn happen under the same lock the park countdown uses, so a second request is refused as *a turn is already running* rather than starting a second agent against the same fortress. A turn in flight also keeps the container awake: closing the last tab starts no countdown until the turn ends.

Every turn is either visibly running or has an exit status. A turn that could not even be started is recorded as failed rather than left saying "running", and a turn the container died under is closed out on the next startup — a record that says running forever is the one failure nothing else contradicts.

When a turn ends the fortress is saved and uploaded before the turn is released, so the work a turn did with nobody watching is not left riding on the container staying up. A save that cannot happen does not fail the turn; the turn ran either way, and the record says which.

**The agent does not drive the screen.** `dfk gui` and `dfk trade open|request|goods` refuse: this game is on a person's display while the agent works, and nothing yet decides which of them holds the cursor. The cursor lock and the pause protocol are the next piece of work. Everything else — dig, build, chop, apply, look, stuck, audit, run, and the DFHack plugins behind them — is struct-path and unaffected.

**The container still has no internet, and never holds the key.** `enableInternet` is false; the agent reaches OpenRouter through the Worker's outbound interception, which forwards exactly one host and two paths and nothing else. Because the Worker is the only route out, it is also where the credential lives: it replaces the `Authorization` header on the way past, and what the container gets is a placeholder. That matters because the boundary between the agent and the game stops at the shell and not at Lua — `dfhack-run lua` is code execution as the game's own user — so a key inside the container is a key the agent can read. This one it cannot, because there isn't one. Set it with `npx wrangler secret put OPENROUTER_API_KEY`; without it the container says so at startup and turns refuse to run.

A local checkout has ordinary internet and no Worker, so there the key is real and lives in the container. `test_live.py` runs the deployed shape anyway: it stands up the Worker's handler as a local bridge, hands the turn the placeholder, and asserts that every request the agent made carried the placeholder and not a credential.

## Save guarantees and limits

- Every snapshot is a **complete DF save**, whether written by a normal exit or by a DFHack `quicksave`. The manifest records which, and the footer shows it.
- A snapshot is never published when there is no save data on disk. "Backed up to R2" cannot appear over an empty archive.
- An unattended save is **verified before it is trusted**: DF must clear its autosave request and stop writing to `save/` before the archive is built. If that cannot be confirmed, DF is left running and the container is held rather than shut down. The fortress is never traded for a cheaper bill.
- Startup restores the most recent complete snapshot before allowing DF to start.
- Failed backup uploads preserve the previous restore point and show a retry button.
- Failed restores prevent launching DF over missing or corrupt saves.
- After a crash, the save files on disk can be uploaded from the UI with **Back up crash state**. Restoring an *older* snapshot still requires operator intervention.
- A platform crash, forced stop, or deployment mid-play can still lose progress since the last snapshot, because RAM is not checkpointed. Press **Save now** before deploying updates, and do not deploy during a turn — a redeploy kills it outright. `/api/status` reports `turns`.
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

`test_saves.py` covers chunking, checksums and commit-last publishing in isolation. `test_turns.py` covers the park lifecycle — what keeps a container alive and what lets it go — and the turn runner around it: that a turn always ends up either running or exited, that the save happens before the fortress is released, and that a turn the container died under is closed out at startup. DF, HTTP and the agent are all stubbed; run either with `docker run --rm cloud-fortress:local python3 /app/test_turns.py`.

`test_agent.py` covers the line between the agent and the harness. There are two unprivileged users in this image on purpose — DF runs as `dwarf`, the model runs as `agent`, and they share the `harness` group and one directory — because an agent given nowhere to put a throwaway script once wrote 23 of them into `dfhack-config/scripts/` in 23 minutes, and every one became a DFHack command the next turn inherited. It asserts the refusals from the agent's side and the sharing from both sides, and that a turn with no key stops loudly and still does its housekeeping. It calls no model, so it costs nothing:

```sh
docker run --rm --user root cloud-fortress:local python3 /app/test_agent.py
```

It runs as root, which neither principal is, so that a refusal is a refusal by the filesystem rather than by `sudo`. `test_integration.py` runs the server against a real DF + DFHack process and a stub R2, and is the check that matters after a version bump. `PLAY_BIN=/bin/echo` puts a two-word stub where the agent goes, so the turn endpoint is exercised over real HTTP without a model, a key, or a token of anyone's credit:

```sh
docker run --rm -e SAVE_URL=http://127.0.0.1:8090 -e PARK_GRACE=2 -e PLAY_BIN=/bin/echo \
  -v "$PWD/scripts/local-container.py:/harness.py:ro" cloud-fortress:local \
  bash -c 'python3 /harness.py & sleep 1; python3 /app/test_integration.py'
```

Neither test loads a fortress. A third one does:

```sh
docker run --rm -e SAVE_URL=http://127.0.0.1:8090 \
  -v /path/to/fixture.tar.gz:/fixture.tar.gz:ro cloud-fortress:local \
  python3 /app/test_fortress.py
```

`test_fortress.py` restores a **fixture save** and drives DFHack's `loadstep` through the title screen to reach a loaded fortress, which is the only way to test anything that needs a map: DF has no headless worldgen or embark, so a fortress has to be restored rather than made. It then checks that the verbs answer from the live fort, that the `dfeval` Lua bridge and the turn's scratch script path work against it, that `dfk report` files, that the screen verbs refuse audibly while the struct-path half of the same verb still answers, that `quicksave` completes **with a fortress loaded**, and that a backup-and-restore round trip brings the fortress anchor back unchanged *and still writable by both principals*. It fails loudly without a fixture rather than skipping.

A fourth calls a real model, and is the only test that costs money:

```sh
docker run --rm -e PLAY_LIVE=1 \
  -v /path/to/fixture.tar.gz:/fixture.tar.gz:ro \
  -v /path/to/openrouter.key:/live-key:ro \
  cloud-fortress:local python3 /app/test_live.py
```

`test_live.py` is the play-test for the thing everything else stubs out: an instruction in English reaching a model, coming back as tool calls, and changing the fortress. It refuses without `PLAY_LIVE=1`. It also stands up the deployed key arrangement — the Worker's outbound handler as a local bridge, a placeholder in the container — so the one path that cannot otherwise be seen before a deploy is exercised here. The key must be mounted readable by the game's user alone (uid 1001, mode 0600); that it is unreadable to the agent is asserted, and so is the fact that every request the turn made carried the placeholder.

That last one is worth its own line. A restore runs as one user, `tarfile` extracting unprivileged cannot set ownership, and the `data` filter strips setgid — so a restore quietly hands the whole harness directory to whoever ran it. Nothing shows at restore time. It surfaces one turn later as an agent that can read the fortress's anchor and not update it, on a fortress that worked perfectly before it was put away. `saves.regroup_harness()` puts it back and the test asserts it did.

### Not covered by automated tests

DF still has no headless world generation or embark, so no test here *creates* a fortress — `test_fortress.py` restores one instead, which covers everything that needed a loaded map. The `quicksave` path with a fortress loaded is now tested, so the play-test this section used to demand is no longer the only evidence.

**Only one test calls a model, and it is opt-in.** `test_live.py` runs a real turn against a real fortress and costs a few cents; nothing runs it by accident. Everything else stubs the agent out, and `test_agent.py` proves a turn refuses without a key and stops loudly rather than quietly.

What else remains untested is the part with a person in it: that closing the last tab parks a **real** fortress and produces a snapshot that restores, end to end through the deployed service. `dfhack.py` fails closed if that misbehaves — an unconfirmed save leaves DF running rather than shutting it down — and the round trip is covered against a fixture, but neither is the same as watching it happen once.

The latest Wrangler local outbound proxy timed out on this machine. The standalone Docker harness in `scripts/local-container.py` was used to test DF separately; the deployed Cloudflare outbound handler was verified through the live service's successful initial R2 lookup.

For a new account, create the bucket named in `wrangler.jsonc`, deploy with `npm run deploy`, and set `ACCESS_TOKEN` with `npx wrangler secret put ACCESS_TOKEN`. Without that secret, the service returns 503 and never opens the game.

`scripts/browser-smoke.mjs` tests login, game startup, the noVNC connection, and the tab split with local Chromium — including the one hazard the split has: the screen must keep its box on the Agent tab and come back the same size, and the viewer count must not drop, because a viewer count of zero starts the park countdown under a player who is still there. It exits non-zero when any of that fails.

```sh
docker run -d --name ui -p 8099:8080 -e SAVE_URL=http://127.0.0.1:8090 -e PLAY_BIN=/bin/echo \
  -v "$PWD/scripts/local-container.py:/harness.py:ro" cloud-fortress:local python3 /harness.py
SMOKE_TURN=1 DIRECT_CONTAINER=1 TEST_ORIGIN=http://localhost:8099 node scripts/browser-smoke.mjs
```

`CHROMIUM=<path>` picks a system browser; otherwise Playwright's own download is used (`npx playwright install --with-deps chromium`). `SMOKE_TURN=1` additionally sends an instruction through the pane and follows it to its exit marker — leave it off against a deployment, since it hands someone's fortress to the agent. Set `TEST_ORIGIN` to target a deployment. Do not run this against a game someone is playing. The access key is read from `.dev.vars` and is not logged.

## References

- [Cloudflare Containers WebSockets](https://developers.cloudflare.com/containers/examples/websocket/)
- [Container bindings and outbound handlers](https://developers.cloudflare.com/containers/configuration/workers-connections/)
- [Container lifecycle API](https://developers.cloudflare.com/containers/reference/container-class/)
- [DF Classic official download](https://bay12games.com/dwarves/index.html)

DF remains the property of Bay 12 Games. The image downloads the official Classic archive and preserves its included licenses.
