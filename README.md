# Cloud Fortress

Private, single-player Dwarf Fortress Classic 53.16 running in Cloudflare Containers.

Live service: https://cloud-fortress.sethtraman.workers.dev

## Play

1. Enter the access key (stored locally in the ignored `.dev.vars` file).
2. Wait. The page starts the game and connects the screen on its own — there is nothing to click.
3. Click inside the screen to use your mouse and keyboard. **⛶** takes the whole page fullscreen — header included — and tapping it again comes back.
4. When you are done, just close the tab.

**On a phone**, add it to your home screen: it installs as an app, opens in landscape with no browser chrome, and taps, drags and two-finger scrolling all reach the game. On Android, **⛶** is how you get rid of Chrome's own bar in landscape; it fullscreens the whole page, so the Fortress/Agent tabs come with you, and the same button gets you back out. On an iPhone installing is the only way to get the whole screen — Safari has no fullscreen for anything but a video, so the **⛶** button hides itself there. An installed copy has its own cookie jar, so the first launch asks for the access key once more. **In landscape there is a key rail down the left margin, beside the game** — level up and down, a d-pad, OK, Back and Pause. They are the keys no soft keyboard has and DF cannot do without, they are DF's own defaults (`w a s d`, `e`, `c`, Enter, Esc, Space), and they cost the picture nothing: the game is limited by height on a phone, so the rails sit in bars that were already there.

A tap is a click, a two-finger tap is a right-click, a drag is a click-and-drag, a long press is a right-drag, and two fingers moving together scroll. That is noVNC's scheme, not one invented here. Two things had to be fixed before any of it worked: DF reads the mouse button once a frame and a tap was arriving as a press and a release in the same instant, which the game never saw at all; and noVNC pulls a second tap onto the first tap's position when they are close together on the page, which on a phone-sized screen is most of a menu. Both are covered by tests that ask DF what happened rather than the page ([EXECUTIVE-CORE.md §10.11](EXECUTIVE-CORE.md)).

There is no service worker and that is deliberate: Chrome's install criteria no longer need one, and a worker that cached `app.js` would serve stale code after a redeploy — which is the bug the `no-cache` header on `/assets/` exists to prevent. The manifest and its icons answer without a session cookie, because a browser fetches both with credentials omitted and would otherwise get a redirect to the sign-in page instead of a manifest. Those five files are served by the Worker itself, from a generated `src/pwa-assets.ts`, and never forwarded to the container — a forward would go through the Durable Object, and a Durable Object fetch *starts the container*, which would let anyone with the hostname boot a fortress by polling an icon. `scripts/make-pwa.mjs` regenerates that file; tier 0 fails if it has drifted from `container/assets/`.

The chrome is one 38px bar: two tabs, what the fortress is doing, when it last reached R2, **Save**, and fullscreen. Everything else appears only when it needs you — a failed backup, a dropped screen. **Fortress** is the game itself; **Agent** is where you tell the agent what to do and watch it work. **On a desktop they are side by side**: the agent takes a column on the right and the game re-scales to fit beside it, so you can watch a turn happen without leaving the fortress. **Fortress** closes the column and gives the picture the whole window back, and the choice is remembered. On a phone, and in any window under 900px or under a finger, they are still two tabs and a dot on the Agent tab means a turn is running while you are looking at the fortress. Neither switching nor opening the column touches the screen connection. `browser-smoke.mjs` prints how much of the window the game is getting, warns if the page can scroll, and asserts that the picture re-scales when the column opens and comes back exactly as it was when it closes, that a click moves the keyboard between the game and the instruction box, and that the viewer stays connected throughout.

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

Harness issues filed by the Pi agent and Dwarf Fortress crash diagnostics live separately under `diagnostics/<container-id>/{agent,crashes}/`. Crash reports include the exit code and bounded tails of DF's standard logs. Signed-in operators can browse and download every report at `/diagnostics`; this route reads R2 directly and does not start the game container.

## Agent turns

`POST /api/turn` with `{"instruction": "dig us a dining hall"}` hands the fortress to the agent for one turn. It returns as soon as the turn is claimed and spawned, not when it finishes — a turn runs for minutes, and nothing between the browser and the container will hold a request open that long. `GET /api/turns` lists the recent turn records and `GET /api/turns/<id>/log` is the live tail of one. `GET /api/turns/<id>/transcript` is the agent's steps as the page polls them — deliberately cut, every step capped and only the last 150 kept — and `GET /api/turns/<id>/transcript.txt` is the same turn whole, as plain text, including the prompt the agent was given (the "Full transcript" link on an open turn). Only a fortress's last 20 transcripts are kept.

**One turn at a time.** The claim and the spawn happen under the same lock the park countdown uses, so a second request is refused as *a turn is already running* rather than starting a second agent against the same fortress. A turn in flight also keeps the container awake: closing the last tab starts no countdown until the turn ends.

Every turn is either visibly running or has an exit status. A turn that could not even be started is recorded as failed rather than left saying "running", and a turn the container died under is closed out on the next startup — a record that says running forever is the one failure nothing else contradicts.

When a turn ends the fortress is saved and uploaded before the turn is released, so the work a turn did with nobody watching is not left riding on the container staying up. A save that cannot happen does not fail the turn; the turn ran either way, and the record says which.

**The screen belongs to whoever is at it.** The agent can take it — `POST /api/screen/take`, from inside the container only — and taking it pauses the game and locks every connected browser out of the keyboard and mouse, while the picture keeps flowing. The player sees a frozen game and a banner saying who has it and why, rather than a cursor fighting theirs. Their input is dropped for the duration, not queued: a click is aimed at the screen that was in front of them, and replaying it onto whatever the agent left behind would invent an intent and sign their name to it. The lock is x11vnc's `-R viewonly` rather than anything of ours, it is released when the turn ends whether or not the turn remembered to, and the page's own `rfb.viewOnly` is a courtesy on top of it — enforcement never leaves the container. The Worker refuses `/api/screen/*` outright, so the loopback check is the second layer and not the only one.

**The verbs that drive the interface take it themselves.** `dfk gui click|flow|hover|pick|dismiss|building` and `dfk trade open|request|goods` each take the screen, do the work and give it back, so the lock spans the verb rather than the click — a player whose game was running is not paused and unpaused between every step. The verbs that only *read* the screen (`dfk gui buttons|screen|focus`, `dfk trade status`) take nothing and stop nobody's game. If the lock cannot be taken, the verb presses nothing and says so: `did NOT happen`, exit 3. If it fails halfway, it returns to the map before letting go, because handing someone their input back inside a half-worked menu is the accident the lock exists to prevent — and DF does not tick while a sheet is up. Successful verbs leave the screen where they put it, so `dfk trade open` then `dfk trade goods` works as a sequence — with the caveat that the lock is off between the two, so under co-play the player has the screen back, sheet and all, until the next verb starts; anything that must not be interrupted goes in one `dfk gui flow`.

That any of this could work under x11vnc was the open question from step 10, and it is answered. `-R viewonly` gates the *client's* input inside x11vnc and leaves XTEST alone, so `xdotool` still aims the real pointer and `gui.click_here()` still presses, with a VNC client connected and draining and the lock held.

`dfk gui` and `dfk trade open|request|goods` still refuse. The lock they were waiting for exists; whether `xdotool` can drive a DF menu under x11vnc at all is a different question and still unanswered. Everything else — dig, build, chop, apply, look, stuck, audit, run, and the DFHack plugins behind them — is struct-path and unaffected.

**While you are watching, the clock is yours.** `/api/status` publishes `timeOwner`: `player` whenever a browser is connected, `agent` when none is. Alone, `dfk run` drives time — closes menus, fast-forwards, unpauses through DF's own re-pauses, and pauses again at the end. With you connected it does none of that. It waits until the requested game time has genuinely passed; if the clock stops, the game shows a banner saying how much time the agent needs and whether the game is paused or most likely held in a menu. Unpause or leave the menu when you are ready. Opening a tab mid-turn is enough to take the clock back, and closing the last tab lets the same invocation drive the remaining time itself.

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
```

`npm run check` is the gate. It builds the image and runs everything that needs neither a fortress, a browser, nor money — about thirty seconds — and it is what should pass before a deploy. The tiers are about **cost**, not importance, and each one is a `scripts/check.sh` argument:

| | what it needs | what it proves |
|---|---|---|
| **0** | nothing | the Worker compiles |
| **1** | Docker | the image builds, opens its port on a *runtime* filesystem, and its logic holds: R2 chunking, the park lifecycle, the turn runner, `wait_for_save`, and the line between the two principals |
| **2** | Docker + a fixture save | the fortress verbs, the clock, the save round trip, and `doctor`, against a real DF with a real fortress loaded |
| **3** | a browser, or money | the page, the side panel and the tab split under Chromium; and, only when named, one real model turn |

```sh
npm run check              # 0 and 1 -- the pre-deploy gate
npm run check:fortress     # 2, needs FIXTURE=/path/to/save.tar.gz
npm run check:browser      # 3, browser only
npm run check:all          # everything
PLAY_LIVE=1 LIVE_KEY=/path/to/openrouter.key npm run check:browser   # spends money
```

Two rules the runner enforces, because both failures print in the same green as a pass: a tier that was **asked for** and cannot run (no fixture, no key) **fails** rather than skipping, and a run that examined nothing fails.

### What each tier is actually checking

**Tier 1.** `test_saves.py` covers chunking, checksums and commit-last publishing. `test_turns.py` covers the park lifecycle — what keeps a container alive and what lets it go — and the turn runner around it: that a turn always ends up either running or exited, that the save happens before the fortress is released, that a turn the container died under is closed out at startup, and that stopping a turn kills the **whole tree** rather than just the script at the top of it (asserted by `pgrep`, because the exit code looks identical either way), and that a stop which *failed* is not written down as a stop — a turn that runs on and finishes by itself must not carry "Stopped by you" in its history. `test_dfhack.py` covers `wait_for_save`'s state machine, which decides whether a fortress is safely on disk. DF, HTTP and the agent are all stubbed.

`test_agent.py` covers the line between the agent and the harness. There are two unprivileged users in this image on purpose — DF runs as `dwarf`, the model runs as `agent`, and they share the `harness` group and one directory — because an agent given nowhere to put a throwaway script once wrote 23 of them into `dfhack-config/scripts/` in 23 minutes, and every one became a DFHack command the next turn inherited. It asserts the refusals from the agent's side and the sharing from both sides, and that a turn with no key stops loudly and still does its housekeeping. It runs as root, which neither principal is, so that a refusal is a refusal by the filesystem rather than by `sudo`. It calls no model, so it costs nothing.

It is also where **stopping a turn** is proved, because that is the half of the stop button no same-user test can see. The server is `dwarf` and the turn's processes are `agent`, so the server cannot signal its own turn's process group — `killpg` checks permission per member and returns EPERM — and a stopper written as a plain `os.killpg` passes every unit test in `test_turns.py`, where both run as one user, then fails in the image. So this file asserts all three halves against the real sudoers rule: that `dwarf` genuinely cannot signal the group, that `dfkit/stop` through `sudo -u agent` can, and that the **grandchild** dies with it. That last one is the failure that matters: a turn is a shell script that runs the agent and waits, bash does not forward signals, and a stop aimed at the process the server holds kills the script and leaves the agent playing the fortress with the claim released behind it — which is exactly the two-turns-at-once the claim exists to prevent.

`scripts/boot-check.sh` boots the image with `--tmpfs /run` and a key present and requires an answer on port 8080. That is not a general smoke test: it reproduces one deploy that failed because `/run` is a fresh tmpfs in the deployed runtime, so a directory the Dockerfile creates there at build time is simply absent at run time. Every test on this machine was green, and the platform reported only "crashed while checking for ports".

**Tier 2.** `test_integration.py` runs the server against a real DF + DFHack process with a stub R2 and `PLAY_BIN=/bin/echo` where the agent goes, so the whole turn endpoint is exercised over real HTTP — 202, the record, the report, the `=== exit N ===` marker, the release — with no model in it. It is the check that matters after a version bump.

`test_fortress.py` restores a **fixture save** and drives DFHack's `loadstep` through the title screen to reach a loaded fortress, which is the only way to test anything that needs a map: DF has no headless worldgen or embark, so a fortress has to be restored rather than made. It then checks that the verbs answer from the live fort, that the `dfeval` Lua bridge and the turn's scratch script path work against it, that `dfk report` reaches diagnostic storage, that a screen verb which cannot take the lock presses nothing and says so while the reading half of the same verb still answers, that **time passes**, that `quicksave` completes with a fortress loaded, and that a backup-and-restore round trip brings the fortress anchor back unchanged *and still writable by both principals*. It fails loudly without a fixture rather than skipping.

`test_switch.py` proves the fortress can be **changed without restarting DF**. A real `xdotool` key — the same X event x11vnc delivers for a browser — opens DF's own options menu, the real cursor presses `Save and return to title menu`, and the game reaches the title screen and loads a fortress again, all inside one process whose pid is asserted either side. It also measures what DF's save panel offers: leaving a freshly restored fortress forks it into a new save folder, and leaving it a second time does not, so the folder count stops growing. This is what corrected `LIFECYCLE.md`'s "quit to title is not possible" — that was true of keys fed through `dfhack-run`, never of a person at the keyboard.

That last one is worth its own line. A restore runs as one user, `tarfile` extracting unprivileged cannot set ownership, and the `data` filter strips setgid — so a restore quietly hands the whole harness directory to whoever ran it. Nothing shows at restore time. It surfaces one turn later as an agent that can read the fortress's anchor and not update it, on a fortress that worked perfectly before it was put away. `saves.regroup_harness()` puts it back and the test asserts it did.

**Tier 3.** `scripts/browser-smoke.mjs` tests login, game startup, the noVNC connection, and the desktop side panel with Chromium — including the two hazards it has. The picture must genuinely re-scale when the column opens (noVNC does that from a ResizeObserver nothing in the page ever triggers, so a canvas that ignored the column would be drawn underneath it), keep DF's 1280×800 shape while narrow, and come back exactly as it was; and a click must move the keyboard, because with both panes on screen nothing but DOM focus decides whether an order is typed into the box or played into the game. The viewer count must not drop through any of it, because a viewer count of zero starts the park countdown under a player who is still there. `SMOKE_TURN=1` additionally sends an instruction through the pane and follows it to its exit marker. `CHROMIUM=<path>` picks a system browser; otherwise Playwright's own download is used (`npx playwright install --with-deps chromium`). Set `TEST_ORIGIN` to target a deployment — but leave `SMOKE_TURN` off there, since it hands someone's fortress to the agent, and do not run any of it against a game someone is playing. The access key is read from `.dev.vars` and is not logged.

`test_live.py` is the play-test for the thing everything else stubs out: an instruction in English reaching a model, coming back as tool calls, and changing the fortress. It refuses without `PLAY_LIVE=1` and is the only test that costs money. It also stands up the deployed key arrangement — the Worker's outbound handler as a local bridge, a placeholder in the container — so the one path that cannot otherwise be seen before a deploy is exercised here. The key must be mounted readable by the game's user alone (uid 1001, mode 0600); that it is unreadable to the agent is asserted, and so is the fact that every request the turn made carried the placeholder.

### `doctor`

```sh
docker exec --user root <container> /app/dfkit/doctor
```

Everything above runs against an image. `doctor` runs against an **instance**, and that is the whole point of it: this container's filesystem is not the image's. A save is restored into it out of R2 before anything else happens, by a process that is not the one that will play the game, and the restore can leave the shared harness directory owned by one principal with the setgid bit gone. Nothing shows at restore time.

So `doctor` checks the invariants *here, now, after the restore*, and checks them by **doing** them — it becomes `dwarf` and it becomes `agent` and it writes a file — rather than by reading a mode bit off a directory. It refuses to run as anyone but root, because a probe that cannot switch user records nothing, does not fail, and passes. The rest is the same shape: a fortress that answers every query and cannot survive a tick, a building holding a pointer to a freed job, a blueprint the play user cannot overwrite so `dfk apply` reuses a stale one and reports success. Instruments that lie. It exits with the number of problems found; `--quick` skips the five seconds of game time the tick check costs.

It also asks the one question that has nothing to do with a fortress: **can the player still touch their own game?** A turn that dies mid-sequence could leave the input lock on, and what the player then meets is a frozen fortress that ignores them, with no error anywhere and every other check green. So `doctor` asks x11vnc whether input is off, and the server whether anything is holding it; off with nobody holding it is a failure, and the message carries the one-line command that lifts it.

Tier 2 runs it last, against the fortress `test_fortress.py` has just restored — which is the state a player actually arrives at.

### What was ported from the source harness's `doctor` and `selftest`, and what was not

Most of both is about things Sky Fortress does not have. There is one fortress per container, so `/opt/forts/.active`, `fort --switch`, `newfort`, retirement and the whole multi-fortress binding property test have nothing to resolve; the narrative, chronicle, calendar and wiki checks belong to material this port deliberately excludes. What survived arrived in three ways:

- **Already covered, and better.** That the harness is read-only to the play user, that the play user has scratch of its own, and that the scratch path is added *search-last* are all in `test_agent.py` and `test_fortress.py` — and the search-last one is checked behaviourally there (a scratch `status.lua` is written and must not answer `dfk status`) where the source only grepped its own source line for the flag.
- **Ported into `doctor`.** The write probes, the save-directory ownership, the blueprint ownership, the `DANGLING` job audit, blocked materials, and the tick check.
- **Newly covered in tier 2.** That time passes at all; that `dfk run` prints the tick range the *clock* shows rather than the one it was asked for; and that `dfk cancel` refuses a bad building id, and a missing argument, in words.

Step 11 added the other half of that, in `test_integration.py` 5c: a real `dfk gui` verb is run as the agent runs it, with the RFB client still connected, and **DF's own focus** is the witness that a control was activated. The lock is polled *while the verb runs*, because taken-and-dropped-around-the-press is not the same claim as held-during-it. There is no fortress in that rig, so the screen under test is the title screen — which is enough, since the pointer mechanism has nothing to do with whether a map is loaded. What is still unproven is `dfk trade open` against a caravan actually at a depot; the fixture has none.

Step 10 added two more, and both are checks on a claim rather than on a flag. Tier 2 takes the screen lock and then drives a **real RFB client through the page's own WebSocket**, asking DF where its mouse is — the lock holds when the same live client cannot move it, lifts when it can again, and the picture keeps flowing throughout. And it runs `dfk run` against a stub server saying `timeOwner: player`, asserting on `pause_state` rather than on the verb's output, because the fortress is the only witness that cannot be talked round.

That last group found three real bugs. `dfk cancel` with no arguments printed its usage and exited **0**, so a caller checking the status saw a successful cancellation of nothing. And `dfk run` unpaused the game exactly once: DF re-pauses itself on any announcement, a freshly loaded fortress always has one waiting ("You have arrived", the weather clearing, a job cancelled for want of a barrel), and the verb then spent its entire window watching a paused game and reported `TIME DID NOT PASS` about a fortress that runs perfectly well. The source harness's turn logs show the same failure in front of a player — first tool call of the session, `16800 -> 16800`. It now re-unpauses whenever the clock has not moved since the last sample.

Checking that claim against those logs turned up a third bug, the same lie told backwards: `the fortress moved -364785 tick(s) [400705 -> 35920]`. `cur_year_tick` resets to zero every 1st Granite, so a run crossing New Year's sees the clock go backwards, never reaches its target, burns the whole window, and then reports failure about a fortress that has just lived through a year. `tick.lua` now folds the year in.

### Not covered by automated tests

DF still has no headless world generation or embark, so no test here *creates* a fortress — `test_fortress.py` restores one instead, which covers everything that needed a loaded map.

**Only one test calls a model, and it is opt-in.** Everything else stubs the agent out, and `test_agent.py` proves a turn refuses without a key and stops loudly rather than quietly.

**Nothing here has touched a physical phone.** The touch checks run against Chromium with touch emulation, which is enough to catch both bugs it caught, and nothing at all is asserted about iOS specifically — the home-screen launch, the separate cookie jar, the selection magnifier on a long press. And a soft keyboard has no Escape and no arrow keys, which DF needs; nothing has been done about that yet.

What remains untested is the part with a person in it: that closing the last tab parks a **real** fortress and produces a snapshot that restores, end to end through the deployed service. `dfhack.py` fails closed if that misbehaves — an unconfirmed save leaves DF running rather than shutting it down — and the round trip is covered against a fixture, but neither is the same as watching it happen once.

The latest Wrangler local outbound proxy timed out on this machine. The standalone Docker harness in `scripts/local-container.py` was used to test DF separately; the deployed Cloudflare outbound handler was verified through the live service's successful initial R2 lookup and then by a real turn reaching OpenRouter through it.

For a new account, create the bucket named in `wrangler.jsonc`, deploy with `npm run deploy`, and set `ACCESS_TOKEN` with `npx wrangler secret put ACCESS_TOKEN`. Without that secret, the service returns 503 and never opens the game.

`CHROMIUM=<path>` picks a system browser; otherwise Playwright's own download is used (`npx playwright install --with-deps chromium`). `SMOKE_TURN=1` additionally sends an instruction through the pane and follows it to its exit marker — leave it off against a deployment, since it hands someone's fortress to the agent. Set `TEST_ORIGIN` to target a deployment. Do not run this against a game someone is playing. The access key is read from `.dev.vars` and is not logged.

## References

- [Cloudflare Containers WebSockets](https://developers.cloudflare.com/containers/examples/websocket/)
- [Container bindings and outbound handlers](https://developers.cloudflare.com/containers/configuration/workers-connections/)
- [Container lifecycle API](https://developers.cloudflare.com/containers/reference/container-class/)
- [DF Classic official download](https://bay12games.com/dwarves/index.html)

DF remains the property of Bay 12 Games. The image downloads the official Classic archive and preserves its included licenses.
