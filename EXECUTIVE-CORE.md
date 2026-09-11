# Porting the executive core into Sky Fortress

Scope memo, 10 Sep 2026. Uncommitted. Nothing here has been built.

Decisions in §1 and §8 are settled. One question remains open and is an
experiment rather than a judgement: whether `xdotool` can drive DF under x11vnc,
which decides if the screen path ships in pass 1 or becomes pass 2 (§7.4).

Sky Fortress (the repo calls itself Cloud Fortress) already hosts a fortress and
streams it to a person. The `/opt` harness already turns intent into verified
game state. This is the case for moving the second thing into the first, what
that costs, and what it is not.

---

## 0. What "executive core" means, precisely

The `/opt` harness does two separable jobs:

- **Executive** — turn an instruction into a real change in the running game,
  then read the game back to find out what actually became of it.
- **Narrative** — turn that verified delta into prose for a player.

The line between them is not "player-facing vs. not". It is **who is allowed to
author a claim**. The executive half only ever reports what it read out of a
struct; the narrative half is the only thing permitted to phrase it. The harness
enforces this today by keeping the acting agent out of `narrative.md` entirely
(`pi-play` lines 155-168, JOURNAL 52/53/56).

That split is why this port is tractable. Everything below classifies against it.

**The core, stated as a list:** the DFHack Lua bridge; the ~2,200 lines of
`dfkit/*.lua` that read and write game state; the `dfk` verb dispatcher over
them; the delta/cursor state model; the verification doctrine and the tests
(`doctor`, `selftest`) that keep it honest; and the turn-execution discipline
(one at a time, survives a server restart, failure is visible).

---

## 1. Decisions taken

Settled 10 Sep 2026. Recorded here because three of them change the shape of the
work below, not just its size.

**D1 — the agent runs in the container, to start.** Add Node and `pi` to the
image; `OPENROUTER_API_KEY` arrives as container env, not baked. The executive
core is a local control surface — `dfk run` alone makes dozens of RPC calls per
game day — so a verb surface over the wire would pay a round trip for each one.
Only the *turn request* is authenticated at the Worker: `POST /turn` reaches
`server.py`, which runs the agent locally. That is `/command` today, minus the
network. Nothing here forecloses moving the agent out later; the verb surface is
the same either way.

**D2 — real time or paused. No in-between.** This is the decision with the
longest reach, and it is a stronger rule than "the agent should not fast-forward".

- `fastforward.lua` and `PLAY_FPS` **leave**. There is no 300 FPS mode, so a
  game day costs what a game day costs (~12s of wall clock) and `dfk run 3` is
  half a minute of real time. That is affordable and it means the player and the
  agent are always watching the same clock.
- The binary is a *speed* rule; ownership follows from it. While a browser is
  connected, the player owns `pause_state` and the agent only reads it. When the
  last tab disconnects, the agent may pause — and should, because an unattended
  fortress that keeps running both drifts (a killed session once let DF run two
  game years and the fort starved) and bills.
- **A consequence worth stating plainly: DF freezes while any menu is on top.**
  That is why `dfk run` currently forces the screen to top level before it
  unpauses. Under D2 it must not — if the player has a menu open, time stops for
  the agent too, and that is *correct*. The agent's observe loop has to report
  "no time passed, the player is in a menu" as a legible state rather than as the
  failure `dfk run` currently raises.

**D3 — invert the chown.** Root owns `/opt/df`; `dwarf` owns only what DF itself
writes. Detail in §2.4.

**D4 — the screen path ships in v1.** Not deferred. `xdotool` goes in the image,
the cursor lock is real work rather than a future note, and `gui`/`trade` are in
scope. This promotes one known unknown onto the critical path — see §6 — and it
should be spiked in P0, because discovering at P5 that `xdotool` cannot drive DF
under x11vnc would invalidate the last phase after everything else is built.

**A protocol that falls out of D2 + D4.** Screen-path work should happen with the
game **paused**: pause, take the screen, drive the menu, unpause. It is
"no in-between" compliant, and it removes the race from the game's side — a
paused DF is not redrawing under the agent's hover. It does not remove the need
for the input lock in `server.py`, because the player's hand is still on the
mouse; it just shrinks what the lock has to protect from "a live simulation" to
"one cursor". When a player is connected and the agent needs the screen, that
pause is a visible interruption and should be announced in the UI, not silent.

## 2. Architectural deltas

### 2.1 The lifecycle collapses, and that is a large scope cut — **premise amended by §11, 10 Sep 2026**

> **The premise below is wrong.** "One game per container" was never true of the
> deployed system: the snapshot already carries every save on disk, and the
> player already picks which one loads, through DF's own title screen. §11
> scopes the correction. What survives here is the *reasoning* — `embark`,
> `newfort` and worldgen still do not port, for the reasons given — and the
> `fortpath()` sentence at the end is reversed.

`/opt` grew a whole multi-fortress lifecycle: `/opt/forts/.active` as the single
record of which fort is live, named saves, `dfk load` restarting DF because
53.16 has no quit-to-title, retirement, `newfort`, `embark`. Sky Fortress has a
different and *already tested* answer: one named Durable Object, one game, R2
snapshots with fail-closed guarantees, restore-before-launch.

These conflict. Sky Fortress's model is better for its context and has
production evidence behind it. So: `dfk save/load/saves/embark/newfort/fort
--switch/--retire` and `.active` **do not port**. That removes `newfort` (140
lines), most of `LIFECYCLE.md`, `embarkstep.lua`, `loadstep.lua`, `savestate.lua`,
and the majority of `selftest`'s 28 host-coupled lines.

`fortpath()` still has to exist, but degenerates to a constant.

> **Amended, §11.** The premise above — one game per container — was wrong, and
> §11 says where. Two of the cuts in this paragraph came back: `fortpath()` is a
> resolver again (§11.4), and `fort --retire` ported after all (§11.9), because
> retirement was never part of the lifecycle machinery this paragraph is cutting
> — it is a record that a fortress's story ended, and it needs no `.active`, no
> named saves and no `load`. The rest stands: nothing here saves, loads, embarks
> or switches.

### 2.2 Fort state must enter the R2 archive — **done, 10 Sep 2026**

`saves.backup()` archives DF's save directories plus `prefs/`. The executive
core's own state is not in there:

```
state/anchor              where the fortress entrance is
state/jobfeed.txt         518 KB on the live fort; the record of what dwarves did
state/jobsnap.txt         jobwatch's baseline
state/report_cursor       what `dfk events` has already reported
state/delta-*.{cursor,feedpos,snap}   per-consumer read positions
```

Lose `anchor` and `dfk where`, `dfk dig home`, `dfk apply` all lose their origin.
Lose `report_cursor` and `dfk events` re-reports the fortress's entire history as
new. Neither fails loudly — they fail *plausibly*, which is the exact class of
bug the README already caught once when every snapshot was a hollow archive of
an empty folder.

So: add the state directory to the archived paths, and assert it against a real
running instance rather than against our own constant — same reasoning that is
already written down there.

**Implemented.** `harness/` is in `saves.SAVE_DIRS`, and `test_fortress.py`
proves the round trip against a real fortress: load, `dfk where` (anchor
116,96,141), quicksave, back up, empty both directories, restore, and the anchor
comes back byte-identical. `LAYOUT` was deliberately *not* bumped — it guards
against save locations having moved, and nothing moved; bumping it would make
every existing snapshot read as "predates the fix" and be ignored, which for the
deployed fortress means discarding it.

One design note: `jobfeed.txt` is append-only and unbounded. On a long fort it
will dominate the snapshot. Truncating it breaks every consumer that holds a byte
offset into it (`delta-*.feedpos`), so rotation needs to be offset-aware or not
happen. Flagging it now rather than discovering it at 50 MB.

### 2.3 Co-play is the default here, not a future feature

At `/opt`, the agent is alone with the game. In Sky Fortress a person may be
holding the mouse. That re-sorts the verb surface into two sets:

**Struct path — ports clean, safe under co-play.** `status` `dwarves` `dossier`
`look` `where` `events` `stuck` `audit` `materials` `dig` `build` `chop` `apply`
`undo` `cancel` `jobwatch` `delta`. None touch the viewscreen or the cursor.
`dig`/`build` go through quickfort (`dfk:802`), not the UI. The player watching
over VNC sees designations appear live — that is the good version of this feature
and it needs no coordination.

**Screen path — needs an exclusive-input lock.** `gui.lua` (325 lines),
`guipoke.lua`, `toplevel.lua`, `mousecal.lua`, and `trade`/`tradeopen` which
depend on them. `gui.click_here()` reads `gps.mouse_x/y` at `feed()` time while
aiming is a separate `xdotool mousemove`, so hover-then-click is a non-atomic
read-modify-write against a resource the human also holds. `toplevel` closes
whatever menu the player has open.

The lock belongs in `server.py`, next to the VNC bridge, because that is where
player input already flows. Not `TURN_LOCK` — that guards turn *spawning*.

Per D4 this ships in v1, and per the pause protocol in §1 the lock's job is
smaller than it first looks: it holds the *cursor and the screen stack* for the
duration of one menu sequence, against a human, while the simulation is stopped.
Queue the player's input and say so on the bar; do not drop it.

> **Amended by §10.9, and it is the queueing that was wrong.** A click is
> recorded against the screen that was in front of the player when they made it;
> replaying it onto whatever the agent left behind manufactures an intent and
> attributes it to them. The input is dropped, and the banner says so. The lock
> itself also did not end up in this proxy — x11vnc has it.

### 2.4 The privilege boundary has no analogue yet

Two `/opt` invariants are Tier 0 tests because both have already failed:
`dfhack-config/scripts/` and everything in it is root-owned, and the agent's
scratch directory is added **search-last** so a scratch `dfkit/status.lua` can
never resolve ahead of the real one.

The Dockerfile currently does `chown -R dwarf:dwarf /opt/df` and then `USER
dwarf`. An in-container agent running as `dwarf` could rewrite any dfkit script —
which is the harness lying to the player through the filesystem, the precise
failure JOURNAL 58 records.

It is worse than just dfkit. That `chown -R` hands the agent's uid the whole
DFHack tree: `hack/scripts/` (stock `quickfort`, `workorder` — everything dfkit
*calls*), `dfhack.init`, and `dfhack-config/blueprints/`, where `dfkit_home.csv`
has to live for quickfort to find it. Installing dfkit under root-owned `/app`
protects dfkit and nothing dfkit depends on, which reopens JOURNAL 58 by a
different route.

So invert the chown: **root owns `/opt/df`; `dwarf` owns only what DF itself
writes.** What that set actually is was established by running DF and looking,
not by reasoning: the logs (`stdout.log`, `stderr.log`, `gamelog.txt`,
`errorlog.txt`), `userdata/`, `prefs/` — **and `dfhack-config/`**, which DFHack
populates on first run with `init/`, `blueprints/README.md` and `stonesense/`.

**Done, and it is not sufficient.** *(implemented 10 Sep 2026; 27/27 integration
checks pass with root owning the tree.)* Write permission on `dfhack-config/`
means `dwarf` can unlink `dfhack-config/scripts/` no matter who owns the
directory or its contents — removing a directory needs write on the *parent*.
Ownership alone therefore cannot reproduce the `/opt` invariant here, because at
`/opt` the game and the agent share a uid harmlessly (root owns the scripts and
neither can touch them), while in the container DF itself needs that directory
writable.

The real fix is a **third uid**: DF runs as `dwarf`; the agent runs as a separate
user with no write access anywhere under `/opt/df`, and the two share group
ownership of `harness/` alone. That lands with the agent in step 6 — recorded
here so it is not mistaken for done. Until then, the only thing that can damage
the harness is DF, and DF does not.

### 2.5 Ship bash; do not rewrite `dfk` into async Python

`server.py` is clean async Python and it would be tidier to have one language.
Resist it. The core is the Lua plus the bridge; `dfk` is a 973-line dispatcher
whose value is the accumulated hard-won behaviour in its comments (`run`'s
"report the time that PASSED, not the time that was asked for"; `cancel`'s
refusal to free a holderless job). A rewrite re-litigates every one of those and
is a second project. Bake bash into the image and call it as a subprocess, the
same way `dfhack.py` already calls `dfhack-run`.

### 2.6 `chronicle-server.py` does not port; `/command`'s discipline does

1,089 lines of narrative web view, and Sky Fortress has its own UI. But three
properties of its `/command` endpoint are executive and were each learned from a
failure:

- **Check-and-spawn under one lock.** Threaded server, two clicks a second apart
  both pass a bare check. `server.py` is async rather than threaded, so this is
  an `asyncio.Lock` — but it still has to cover both.
- **A turn survives a restart of its parent.** `KillMode=process` on the unit
  exists because every `systemctl restart chronicle` — i.e. every edit — would
  otherwise SIGTERM a running turn. The container analogue is that a redeploy
  mid-turn is a *guaranteed* kill, and the README already says press Save now
  before deploying. A turn needs the same warning or the same protection.
- **`=== exit N ===` in the log.** Without it a failed turn is invisible: the
  agent exits non-zero and writes nothing the player can see.

Note `run_in_progress()` matches on the **first two argv entries**, never the
whole command line — the wide match once found the very shell that was asking.
Same bug family as `pkill -f` killing its caller.

### 2.7 `PLAYMODE.md` splits; the doctrine comes too

168 lines mixing executive rules with voice. The executive half — verify the
outcome not the acknowledgement, a failed write is fatal, name the subject in
every number, scope every total, silence is a failure, surface invisible
blockers — is core and should land as a doc in this repo. It is the same table
`BUILDER.md` opens with, and it is the single most valuable artefact in the
harness. The voice half stays at `/opt`.

Also core, and easy to lose because it reads like a note: **a manager work order
with no `material_category` never produces an item** in 53.16
(`RESEARCH-pi-resources.md`, reproduced on a test instance). And **every job in
53.16 reports `order_id = -1`**, so order progress is only answerable by reading
`amount_left`, letting days pass, and reading it again.

---

## 3. Inventory

Disposition: **port** as-is · **adapt** · **leave** at /opt · **defer**.

### Bridge and dispatcher

| component | lines | disp. | note |
|---|---|---|---|
| `lib/dfeval` + `cl/e.lua` | 33 | port | file-based bridge; less load-bearing here since `dfhack.py` already execs argv without a shell, but keep for parity |
| `lib/lib_screen.lua`, `lib_click.lua`, `dfscreen` | 55 | adapt | needs `xdotool` in image (D4) |
| `dfkit/util.lua` | 189 | adapt | `fortpath()` degenerates to a constant (§2.1) |
| `dfk` | 973 | adapt | **27 lines** carry host assumptions: 12× `/opt/dfkit`, 9× `.active`, 3× `systemctl`, 3× `/opt/forts`, 2× `/opt/dwarf-fortress`, 1× `/home/dwarf`. The path rewrites dominate: DF is at `/opt/df` here, not `/opt/dwarf-fortress` |
| `dfhack-config/blueprints/*.csv` | 42 files, 20 `dfkit_*` | port | **P0 dependency** — `dfk dig home` is `quickfort run dfkit_home.csv` (`dfk:802`). Must live where stock quickfort looks, and be root-owned (§2.4) |

### Struct-path Lua — ports essentially clean

| component | lines | disp. |
|---|---|---|
| `status` `look` `where` `events` `dwarves` `tick` `materials` | 225 | port |
| `dossier.lua` | 206 | port |
| `delta.lua` | 145 | port — but see state-archiving (§2.2) |
| `jobcancel.lua` | 124 | port — the anti-SIGSEGV path; do not simplify |
| `jobaudit.lua` | 122 | port |
| `jobwatch.lua` | 73 | port |
| `findspot.lua` | 70 | port |
| `chop.lua` | 61 | port |
| `stuck.lua` | 54 | port |
| `sitecheck.lua` `istrading.lua` | 16 | port |
| `screendump.lua` | 28 | port — already effectively reimplemented in `live_view()` |

### Time and screen

| component | lines | disp. | note |
|---|---|---|---|
| `pause.lua` `unpause.lua` | 9 | adapt | agent reads only while a tab is open; owns pause when none is |
| `fastforward.lua` + `PLAY_FPS` | 6 | **leave** | D2: no in-between speed exists |
| `dfk run` | ~40 | adapt | becomes *observe*: keeps the jobfeed reporting, drops unpause/FPS/`toplevel`, and reports a player-held menu as a state rather than a failure |
| `gui.lua` | 325 | port | D4: in v1. Needs `xdotool` in the image + the cursor lock |
| `guipoke.lua` `toplevel.lua` `mousecal.lua` | 125 | port | same. `toplevel` may no longer be called implicitly by `run` |
| `trade.lua` `tradeopen.lua` | 129 | port | unblocked by D4 |

### Lifecycle — mostly does not port

| component | lines | disp. | note |
|---|---|---|---|
| `loadstep.lua` | 71 | **port** | *Corrected.* Not multi-fort lifecycle — it is the only unattended path from title screen to loaded save, which §9 needs to test anything at all. Uses `g.click`, which writes `gps.mouse_*` directly, so it does **not** depend on the step-0 `xdotool` spike |
| `embarkstep.lua` `savestate.lua` | 203 | leave | Sky Fortress owns save/restore |
| `newfort` | 140 | leave | one game per DO |
| `dfk save/load/saves/embark/fort` | — | leave | superseded by `saves.py` + R2 |
| `headless-save.lua` | n | leave | `dfhack.py` already does this, with verification |
| `LIFECYCLE.md` | 147 | leave | except the co-play invariants |

### Discipline and tests

| component | lines | disp. | note |
|---|---|---|---|
| `doctor` | 203 | adapt | 19 host-coupled lines; the invariant checks are the point |
| `selftest` | 517 | adapt | 47 host-coupled lines, most in lifecycle tests that leave with §2.1 |
| `turn` | 14 | adapt | becomes the `/turn` handler (§2.6) |
| `pi-play` | 189 | adapt | scratch-dir + search-last logic is core; model routing is config |
| verification doctrine (`PLAYMODE.md` half, `BUILDER.md` table) | ~120 | **port** | highest-value artefact in the harness |
| `JOURNAL.md` | 1,523 | reference | do not copy; cite by number |

### Narrative — does not port, with one exception

| component | lines | disp. | note |
|---|---|---|---|
| `narrator.ts` | 302 | leave | including `note_intent`, whose only consumer is the narrator's `hint`. Nothing in this scope reads it |
| `dwarf-voice.ts` | 112 | **split** | `dwarf_dossier` and `dwarf_roster` are executive reads over `dfk dwarf`/`dwarves`; only the voice guidance is narrative. Moot unless D1 lands in-container with `pi` — an agent holding bash already has both verbs |
| `chronicle-server.py` | 1,089 | leave | §2.6 |
| `chronicle` verb, `narrative.md`, `playbook` | — | leave | |
| `wiki-fetch` `wiki-lookup` + cache | 233 | defer | executive (how the game works) but independent; easy later |
| `brewkeep.lua` | n | defer | standing automation — executive, but decide the policy first |
| `play` (python driver) | 151 | leave | already superseded, and its allowlist design is documented as wrong |

**Rough totals:** ~1,400 lines of Lua, ~1,100 lines of bash/docs, and 20 dfkit
blueprints port or adapt. ~2,000 lines are left behind, most of it lifecycle and
narrative. The adaptation work is concentrated in ~93 host-coupled lines across
`dfk`, `doctor` and `selftest`, and most of those are path rewrites rather than
logic changes.

---

## 4. Phases

- **P0 — bridge up, and one spike.** Bake `dfkit/*.lua`, `dfeval`, `cl/e.lua`,
  the 20 `dfkit_*` blueprints and `dfk` into the image. Invert the chown (§2.4),
  add `xdotool` and Node, keep search-last. **Spike first: can `xdotool` +
  `gui.click_here()` drive a DF menu under x11vnc?** D4 puts the screen path in
  v1, so the answer has to exist before the rest is built around it. Green when
  `dfk status`, `look`, `dwarves`, `events` return real data from the container's
  own DF, and one menu click lands.
- **P1 — state survives a restart.** Add `state/` to `saves.backup()`; extend
  `test_integration.py` to assert it against a real instance. Green when a
  container stop/start preserves the anchor and `dfk events` does not re-report
  history. *This gates everything else — without it the core forgets the fortress.*
- **P2 — the agent, in-container.** Node + `pi`, key as container env, scratch
  dir per turn with search-last. Port `pi-play`'s sandboxing; leave its model
  routing as config.
- **P3 — `/turn`.** Authenticated endpoint on the Worker, execution in
  `server.py`, carrying the three properties in §2.6.
- **P4 — discipline.** `doctor` and the surviving `selftest` tiers, wired into
  the existing `npm run check` / docker test path. Not last for a reason: it is
  what stops every phase after it from lying about itself.
- **P5 — the screen path.** Cursor lock in `server.py`, pause protocol, then
  `gui` and `trade`. Built last, de-risked first.

P0 and P1 are the port. P2-P3 are the product. P4 is what keeps it honest. P5 is
the riskiest and the only one whose feasibility is not yet established.

## 5. What this deliberately does not do

- Rewrite `dfk` in Python (§2.5).
- Bring the chronicle, the narrator, the voice extension's guidance, or
  `narrative.md`. None of the narrative material, and the executive core genuinely
  does not depend on any of it — the dependency runs the other way.
- **Produce narration of any kind.** Stated separately because it is the easy
  boundary to erode: a turn has to return *something*, and the temptation is to
  make that something readable. It is not prose. **What a turn returns is a
  verified change report** — what was designated, what was queued, what the game
  said became of it, and what did not happen. `dfk`'s existing output is already
  exactly this and is the format. Whoever builds P3 inherits this line: if the
  turn output ever needs a voice, that is a different project consuming this one.
- Reproduce multi-fortress lifecycle. Sky Fortress's single-game model is the
  better answer here and already has tests.
- Touch the `/opt` harness. Nothing above requires changing it, and it stays the
  place where narrative play happens.

## 6. Known unknowns

- **`xdotool` under x11vnc — now on the critical path (D4).** At `/opt`,
  `xdotool click` does nothing: there is no window manager to deliver button
  events, so clicks go through `gui.click_here()` while `xdotool` only *aims*.
  Whether x11vnc changes either half is untested. This is the P0 spike; if it
  fails, the screen path needs a different aiming mechanism and P5 changes shape.
  **Closed, 10 Sep 2026 (§10.9, §10.10).** Both halves work. `-R viewonly` takes
  the player's hands off the screen and gives them back, proved against a live
  RFB client through the real proxy with the picture still flowing. And x11vnc
  changes *neither* half of the aiming: its lock gates the client's input inside
  x11vnc and leaves XTEST alone, so `xdotool` still aims and `gui.click_here()`
  still presses -- with a client connected and draining, and the lock held. P5
  keeps its shape. `dfk gui` and `dfk trade` are un-gated.
- ~~RPC port enablement~~ — **closed, verified locally 10 Sep 2026.**
  `BUILDER.md` records that `DFHACK_PORT=5000` must be in the launcher env or DF
  opens no sockets; that is a property of the `/opt` launcher, which runs
  `./dfhack` directly. This container runs `./dwarfort` and lets DF load DFHack
  through `dfhooks_dfhack.ini`. `test_integration.py` was run against the locally
  built image and passed, which means `dfhack.probe()` reached DF over RPC with
  no port env set. The bridge is free here. Nothing further owed.
- **Turn cost under co-play at real time.** D2 makes a turn honest but slower:
  no fast-forward means `dfk run 3` is ~36s of wall clock during which the player
  is also playing. §2.3 makes that safe; it does not make it *pleasant*. What a
  turn does with that latency is out of scope here — see §5.

---

## 7. Pass 1 — the first deployable slice

Added after reviewing the UI. Everything here is P0-P3 plus one gap the UI
question exposed. The screen path is discussed separately below.

**In:**

1. **Image** — invert the chown (§2.4); bake `dfkit/*.lua` (struct-path set),
   `dfeval`, `cl/e.lua`, the 20 `dfkit_*` blueprints, `dfk`, plus Node and `pi`.
2. **State in the archive** (§2.2) — `state/` into `saves.backup()`, asserted in
   `test_integration.py` against a real instance. Still the gate.
3. **`/turn`** — authenticated at the Worker, executed in `server.py`, carrying
   the check-and-spawn lock, restart survival, and the `=== exit N ===` marker.
   **Done, 10 Sep 2026** — see §10.7. Restart survival is the one part that did
   not port: a redeploy kills the container, so it is a warning in the README
   rather than a mechanism.
4. **Park must not fire during a turn** — new, see below.
5. **Two-tab UI** — live game, agent sessions. **Done, 10 Sep 2026** — see
   §7.2, where all three hazards turned out to have the same answer.

### 7.1 The turn/park collision — **done, 10 Sep 2026**

`viewer_left()` starts a `PARK_GRACE` countdown, and `park()` proceeds if
`not self.viewers and self.phase == 'playing'`. An in-flight agent turn is
invisible to both. So: player closes the tab, ten minutes pass, the container
saves and shuts down **underneath a running turn**.

The fix is symmetric with the viewer counter already there — a turn is a
non-viewer reason to stay alive. Not a longer grace period: a turn's length is
not known in advance, so there is no grace long enough.

**Implemented, with one design change made during the build.** The first cut had
`turn_started()` cancel any pending park *and* `park()` re-check the counter —
two mechanisms preventing the same thing. A mutation test settled it: with the
under-lock check deleted, every test still passed, because the cancel always won
the race first. Two mechanisms racing to prevent the same thing means neither is
the one under test.

So there is now exactly one: `turn_started()` is async, claims the fortress under
the same lock `park()` uses, and refuses if the phase is not `playing` — a turn
can never be admitted against a fortress that `park()` is already shutting down.
It does not cancel anything. `park()` re-reads the counter on waking and stands
down on its own, clearing its handle so a later park is still possible.

`test_turns.py` covers it, and each of its claims was checked by breaking the
code and confirming the right test failed: dropping the under-lock check, never
decrementing, admitting a turn against a dead fortress, and leaving a stale park
handle each fail exactly one test.

This is the container-native form of the `KillMode=process` problem in §2.6. At
`/opt` a restart killed a turn; here it is the idle timer.

### 7.2 Three hazards in the tab split

**Do not disconnect the VNC socket on tab switch.** `viewer_joined/left` counts
sockets. If switching to the sessions tab tears down the RFB connection, viewers
drops to zero and the park countdown starts while the player is still sitting
there. Hide the pane visually; keep the socket.

**Confirm noVNC re-fits when the pane comes back.** `app.js:62-63` sets
`scaleViewport = true` and `resizeSession = false`, and registers no resize
handler of its own — so scaling rests entirely on noVNC's internal observer, and
whether that fires on a `display:none` → visible transition is untested. A hidden
pane has zero dimensions, so if it does not fire, the canvas comes back mis-sized.
Check it before choosing how to hide the pane; `visibility`/`position` hiding
sidesteps the question if it turns out to matter.

Related and certain: `browser-smoke.mjs` asserts the game fills ≥95% of the
viewport. It now has to know which tab is showing, or it will either fail or,
worse, pass against a hidden canvas.

**Settled, 10 Sep 2026, and the three hazards collapsed into one decision.**
The panes are stacked, not swapped: `#screen` keeps its full box in both tabs
and the agent tab only sets `visibility:hidden` on it. That answers the noVNC
question by never asking it — the container's dimensions never change, so there
is nothing for the observer to fire about — and it makes the socket question
trivial, because a tab switch is one CSS class and touches no connection.
Measured rather than asserted: the canvas is 1440x900 before, during and after a
round trip to the agent tab, and `viewers` stays 1 across it.

The polling rule held too, and is now checked: with nothing running, the pane
issues **zero** requests in nine seconds. It polls every three seconds only
while a turn is in flight, which is the state that should hold a container
awake anyway (§7.1).

Two things the browser found that reading could not. Sending a turn opens that
turn's log immediately, so `browser-smoke.mjs` clicking to open it was actually
clicking to *close* it — the test was asserting against a race it had created.
And the header's Send button is driven by `/api/status`, which the game tab
polls every fifteen seconds; left to that, a finished turn leaves "a turn is
running" on screen and Send greyed out for up to another fifteen. The turn list
now refreshes the status the moment it sees the turn end.

**Polling is the regression risk.** The README records deliberate work to stop a
forgotten tab pinning a container awake: the page stops polling once nothing can
change without a click. A sessions tab that polls turn progress reintroduces
exactly that. The rule that keeps both properties: poll while a turn is actually
in flight (which *should* hold the container awake, per §7.1), and stop when the
session list is static, same as today.

### 7.3 What the sessions tab shows

Per §5 there is no narration, so a session is: the instruction given, the
verified change report, the exit status, and the live tail of `turn.log` while
one is running. That is `dfk`'s own output plus a marker — no new format, and
nothing that needs a voice to be readable.

### 7.4 The screen path, and D4

D4 said do not defer it, and this does not defer the *decision*. But its
feasibility rests on an untested question (§6: `xdotool` under x11vnc), and
blocking a first deploy on an unknown is how a first deploy stops happening.

Recommended: **the spike runs in pass 1** — it is an afternoon, and it decides
whether the screen path exists at all. Ship `gui`/`trade` in pass 1 if the spike
is clean; otherwise pass 1 goes out on the struct path and the screen path is the
whole of pass 2. Either way nothing is designed around an assumption that has not
been tested.

**Settled differently, and for a reason the spike does not answer.** The screen
verbs are *gated*, as of step 7: `dfk gui` and `dfk trade open|request|goods`
refuse, `AGENT.md` does not offer them, and the help text says so. Not because
the spike failed — it has not been run — but because the ordering was wrong.
`/turn` ships before the cursor lock (§2.3), so without a gate the first live
turn from the deployed service could drive DF's menus while a person had their
hands on the same interface: the exact collision this document opens with.

The gate is honest advertising and not a boundary. The agent has a shell and can
call `dfkit/guipoke` itself; what the gate ensures is that nothing *offers* it a
screen verb and that reaching for one fails loudly instead of half-working. It
comes off when the lock and the pause protocol land.

One screen operation is deliberately **not** gated: `dfk run` sends LEAVESCREEN
until the focus is the map, because DF does not advance time with a menu on top.
Gating it would gut the agent — advancing time is most of playing. So a turn that
runs the clock still closes a watching player's menus, and that is a known cost
until the lock exists rather than an oversight.

---

## 8. Pi sessions as a second session lifecycle

**Settled 10 Sep 2026**, alongside D1-D4. A Pi session is treated like the game
session: both die on container shutdown, and after the game is loaded the user
either resumes the old one or starts fresh — with *new session plus carry-forward*
as the default and resume as an offered choice (§8.2, §8.3).

**The symmetry is right and the sequencing is right.** A Pi session that outlives
its game is a context holding beliefs about a fortress that is no longer loaded:
where the entrance is, what was dug, who is alive. That is the same class of
error as `/opt/forts/.active` disagreeing with the save that is actually
loaded — which every `dfk` verb refuses on, by design. Tying the two lifecycles
together closes it structurally rather than by check.

Likewise, no session may start before `dfhack.probe()` reports a fortress
loaded. Its `fort` field already carries this. A turn that begins against the
title screen reads an empty world and every answer it gives is true and useless.

### 8.1 Three mechanical consequences

**Pin `--session-dir` explicitly, and archive that directory.** Two halves of one
change, in this order because the second depends on the first.

`pi` defaults to `$HOME/.pi/agent/sessions/<slug>/`, where the slug is derived
from the working directory — the live sessions sit under `sessions/--opt--/`.
In-container the cwd differs, so the slug changes and every prior session is
silently orphaned: not an error, just an empty resume list. Pin the directory
instead of inheriting it, and the archive then has one stable path to name.

That pinned path must go into `saves.backup()`. Without it, "resume your session"
means "resume until the container sleeps" — a promise the UI makes and the
storage silently breaks. Exactly the hollow-snapshot failure the README already
caught once. Same argument as `state/` in §2.2; it should ride in the same
change.

**Prune.** 34 sessions is 12M today and it only grows, and it now rides in every
snapshot. `pi-play` already keeps the last 20 scratch dirs and drops the rest;
sessions want the same policy. Not urgent — R2 archives chunk at 16 MiB — but
monotonic growth in a backup path is worth capping before it is a problem.

### 8.2 The tension worth weighing

`pi-play` deliberately abandoned long-lived sessions, and the reason is recorded:
at 1,125 messages and ~484k tokens the agent was answering a user message from
three turns earlier by name, and drifted out of English mid-reply. One session
per turn was the fix (JOURNAL 57). Offering resume reintroduces exactly the shape
that rotted.

The variable is the model. That rot was on a cheap one ($0.075/$0.25 per Mtok).
Resume is reasonable on a large-context model and will reproduce the documented
failure on a cheap one — so **resumability is a property of the model the image
ships, not of the feature**. If the cheap model stays, resume should not be the
default, and the UI should not present it as the safe choice.

### 8.3 What carries continuity instead

At `/opt`, continuity between turns is the chronicle, and §5 excludes it. So the
question the proposal exposes is real: what does a fresh turn know?

For an executive core, mostly **the game is the memory**. `state/anchor`,
`dfk look`, `dfk events`, `dfk status` and the jobfeed are read out of live
structs and are strictly better evidence than a transcript of what an agent
believed. A fresh session is not amnesiac about the fortress.

It is amnesiac about two things the structs genuinely do not hold: **what the
player asked for**, and **what was already tried and failed**. Those are the only
real gap — and the sessions tab (§7.3) already collects them in executive form:
instruction, verified change report, exit status. Feeding the last few of those
into a fresh turn is the same move `pi-play` makes with the chronicle today,
without prose and without carrying a rotting context.

**Decided:** lifecycle symmetry in full; *new session with carry-forward* is the
default; resume is offered, not obvious. The session directory is archived either
way — a resume option backed by ephemeral disk is worse than no resume option.

---

## 9. Step -1: developing and testing this locally

Scoped last, sequenced first. Everything above is unverifiable without it.

### 9.1 The gap that blocks all of it

The README states it plainly: *"DF has no headless world generation or embark, so
no automated test here loads an actual fortress."* `test_integration.py` runs
against a real DF and stub R2 — with **no fortress loaded**. That is sufficient
for the save/backup paths it was written for, because those work at the title
screen.

It is useless for the executive core. `status`, `look`, `dwarves`, `events`,
`dig`, `build`, `stuck`, `audit` all require a loaded map; against the title
screen every one returns "no fortress loaded" and a green test suite would prove
nothing. **Every verb in this port is currently untestable in this repo.**

### 9.2 Restore a fixture; do not generate one

The instinct is to automate worldgen and embark. Do not: embark placement is the
one step `/opt` never finished (JOURNAL 41), it needs a real cursor, and it takes
minutes per run. Wrong tool for a test loop.

The container already restores a save on startup. So the fixture *is* a snapshot,
and the rig is the path that already exists:

1. **Take a real save.** `/opt` has several; `saveink` is 5.7 MB, DF 53.16 /
   DFHack 53.16-r1.1 — the same versions this image pins, so it is portable as-is.
2. **Do not commit it to git.** Keep it in R2 beside the real snapshots under a
   fixture key, or bind-mount it for local runs. A 5.7 MB binary in the repo is
   a version-locked liability the moment the Dockerfile bumps DF.
3. **Restore, then load.** Restoring puts files on disk; DF still boots to the
   title screen. `loadstep.lua` is what clicks through it unattended — hence the
   correction in §3. It clicks via `g.click`, which writes `gps.mouse_*` itself,
   so this works whether or not the step-0 spike succeeds.

   **Verified 10 Sep 2026.** The fixture was extracted into the container's save
   directory, DF started, and `dfkit/loadstep` looped: `STEP continue` →
   `STEP world` → `STEP game` → `BUSY` ×3 → `LOADED`, with
   `dfhack.isMapLoaded()` and `dfhack.world.isFortressMode()` both true. The
   struct-path verbs then answered from the live fort: `status` (Rimhushed, 27th
   Granite year 53, 2 dwarves, 14 dead), `where` (anchor 116,96,141 on a
   192×192×160 map), `dwarves`, `look` and `events`. **A fortress can now be
   loaded and interrogated by an automated test, which is what §9.1 said was
   missing.**
4. **Assert the fortress is up before running anything.** `dfhack.probe()`
   already reports `map` and `fort`. A verb suite that runs against the title
   screen must fail loudly, not report zeroes.

### 9.3 Use the harness that already works

`npm run dev` is not the loop: the README records that Wrangler's local outbound
proxy timed out on this machine, and that `scripts/local-container.py` — a stub
R2 in a plain Docker run — was used instead. That harness is the right place to
grow steps 1-4. Extend it to serve the fixture and to do the restore-and-load
above; leave the Wrangler path for the Worker-level work in step 7.

**Verified working, 10 Sep 2026.** Docker was not installed on this host; it is
now (`docker.io` 26.1.5 from trixie, `overlay2`, running inside the Proxmox LXC
without extra configuration). The full loop was exercised end to end:

    docker build -t cloud-fortress:local .                    # both checksums OK
    docker run --rm cloud-fortress:local python3 /app/test_saves.py   # 6 tests, OK
    docker run --rm -e SAVE_URL=... -v .../local-container.py:/harness.py:ro \
      cloud-fortress:local bash -c 'python3 /harness.py & sleep 1; \
      python3 /app/test_integration.py'                       # ALL CHECKS PASSED

So the rig is real and the only thing missing from it is the fortress — which is
what §9.2 is for.

**The fixture is built.** `tiristthibam` — a retired fortress in its own world
(Osaorid), so nothing live depends on it — is packaged at
`/opt/fixtures/tiristthibam.tar.gz`: 12 MB, 200 files, sha256
`1ef7e4f77d95ac63909a45a1942f6624078c2e4e7435a7301feafd9878572d30`. It has **not**
yet been loaded in the container; that needs `loadstep.lua` and `dfkit/gui` in
the image first, which is roadmap steps 2-3.

`/opt` solves the same problem with a whole second DF instance
(`dwarf-fortress-test-start`, port 5001, its own `$HOME` and X display). The
container equivalent is just a second container, which is strictly easier — one
of the few places this port simplifies rather than complicates.

### 9.4 What the tiers look like

- **Tier 0 — invariants.** Root owns the DFHack tree; scratch is search-last;
  `state/` and the pinned session dir are inside the archive. These are the ones
  that have already failed at `/opt`, and they are cheap: file ownership and a
  path check.
- **Tier 1 — verbs against a loaded fixture.** `status`, `look`, `dwarves`,
  `events`, `where` return real values. This is the tier that does not exist today.
- **Tier 2 — round trip.** Restore → load → designate → advance → verify the
  change in the structs → back up → restore again → the change is still there.
  This is what proves §2.2, and it is the single most valuable test in the plan.
- **Tier 3 — turn and park.** A turn holds off `park()` (§7.1); a killed turn
  leaves an `=== exit N ===` marker; two concurrent turn requests produce one turn.

### 9.5 Browser smoke needs the fixture too

`browser-smoke.mjs` currently carries the warning *"Do not run this against a game
someone is playing."* With a fixture and a disposable container that warning goes
away, and it can grow the tab assertions from §7.2 — which it needs anyway, since
a hidden canvas would otherwise pass its ≥95% viewport check.

---

## 10. Findings from the implementation

Recorded as they were hit, 10 Sep 2026. Steps -1 through 3 of the roadmap.

### 10.1 The anchor could silently stop being fixed

`where.lua` opens `state/anchor` for writing and ignores a failed open:

    local w = io.open(FILE, 'w')
    if w then w:write(...) ; w:close() end

If the write fails, it still prints the anchor, so the call looks successful. The
next call finds no file and recomputes the anchor from wherever citizen #1 is
standing — and the comment at the top of that file says the anchor must be FIXED
or successive digs will not line up. A silently moving fixed point.

This surfaced because the container had no `state/` directory: `/opt` never hits
it, since `dfk newfort` creates the directory and `newfort` does not port. The
port fixed both ends — `util.fortpath` now creates the parent via
`dfhack.filesystem.mkdir_recursive`, and a new `util.writefile` makes a failed
harness write fatal, per the harness's own second rule.

**The latent bug is still in `/opt`**, harmless there only because the directory
always exists. Worth a JOURNAL entry; not fixed here, since §5 says this work
does not touch `/opt`.

### 10.2 A test that owned the game's tree

`test_integration.py` proved the fail-closed guarantee — a save that cannot be
confirmed leaves DF running — by `chmod 0644` on the real `dfhack-run`. That
worked only because the game's uid owned the whole DF tree, so inverting the
chown broke it. Two things made the obvious fix wrong:

- Reassigning `dfhack.RUN` from the test does nothing: `server.py` runs in its
  own process (`scripts/local-container.py` spawns it), so the break has to be
  on the filesystem.
- Nothing the test can write to is on the path DFHack uses.

Resolved by giving `dfhack.py` a `DFHACK_RUN` override (unset in production) and
having the harness install a shim that fails while a flag file exists. The test
now breaks something it owns, and the guarantee is still covered.

The general shape is worth remembering: **a test that depends on loose ownership
is testing the harness's permissions as much as its behaviour**, and it fails the
moment the permissions get correct.

### 10.3 What `dfk` lost in the port

973 lines to 604. Removed: `save`, `saves`, `load`, `embark`, `newfort`, `fort`,
`forts` (Sky Fortress owns the lifecycle, §2.1); `said`, `chronicle`, `playbook`
(narrative, §5); `doctor`, `test`, `wiki` (not yet ported). `df_restart` went
with them — the container is the unit of restart. `df_savedir`'s multi-instance
scan went too: it existed to stop two DF instances writing into each other's save
directory, and there is only one here.

`fortpath` collapsed to a constant on both sides, bash and Lua, and both honour
`DFK_HARNESS` so a test can point them at a scratch directory together.

### 10.4 Two things the round trip settled for free

**quicksave works with a fortress loaded.** The README listed this as the one
path no automated test could reach, to be confirmed by playing a fort manually.
`test_fortress.py` reaches it: `dfhack.save_now()` completed and the resulting
snapshot restored. Worth noting *why* it works here when `BUILDER.md` records
`quicksave` as a silent no-op headless — it performs the save inside a
`gui.Screen`'s `render()`, and this container runs under Xvfb with a real render
pass rather than `DFHACK_HEADLESS`. The two facts do not conflict; they are
about two different ways of running DF.

**Every verb was answering with a warning on line 1.** `LC_ALL=C` in the image
makes `dfhack-run` emit `locale::facet::_S_create_c_locale name not valid` on
every call, and `dfk`'s output filter did not drop it — so the first line of
every verb was a C++ locale complaint rather than the answer, and any caller
reading line 1 got the warning. `dfhack.py` already dropped it; `dfk` does now
too. Cosmetic, except that the audience for verb output is a model reading it
literally.

### 10.5 The privilege boundary is real, and it stops at the shell

Step 6 gives the image three principals: `dwarf` runs DF and the server, `agent`
runs the model, and `harness` is the group they share so they can both write one
directory. `sudo` grants `dwarf` exactly one thing — running `/app/dfkit/play`
as `agent` — and `test_agent.py` asserts both halves: the agent cannot write
`/app`, cannot add a script to `dfhack-config/scripts/`, and cannot move that
directory out from under DFHack; and either principal can update a file the
other one wrote.

**What it does not close, and must not be described as closing:** `dfhack-run
lua` is arbitrary code execution *inside the DF process*, which is `dwarf`. An
agent that means to edit the harness can still do it that way, and so can it
read the API key. Closing that would mean restricting the DFHack RPC surface,
and DFHack is the agent's entire medium — the harness's own rule is that a
missing `dfk` verb is a fact about `dfk` and not about the game.

So the honest claim is narrower than §2.4 implied: this closes the **accidental**
path, which is the one with an incident behind it (JOURNAL 58 — 23 throwaway
scripts written into the harness's script directory in 23 minutes, plus an
in-place edit to a harness script, because the agent had nowhere else to put
them). It does not make the agent untrusted code. The scratch directory, added
**search-last** so it can add names and never replace them, is what actually
removes the reason to reach for the harness directory in the first place.

The API key got the same treatment and the same caveat, and then step 7 closed
it properly. `server.py` still writes what arrives in the environment to a file
only the shared group can read and removes it from `os.environ` before anything
is spawned, which keeps it out of crash dumps, `ps e` and argv. That was never
the same as hiding it from the agent, and it could not be made so from inside
the container: whatever the agent must present to the model, the agent can read.

What changed is that the container stopped being where the credential is. With
`enableInternet` false, the Worker's outbound interception is the container's
*only* route to OpenRouter, and a chokepoint that everything must pass is a
place a header can be rewritten. The Worker holds the secret, replaces
`Authorization` on the way past, and hands the container a placeholder. So the
question "can the agent read the key" stops being about permissions: there is no
key inside the container to read.

The general shape is worth keeping in mind for anything else the agent must be
given: **a confined process cannot be denied a credential it has to present,
so move the presenting somewhere it cannot reach.** It only became available
because cutting off the internet forced every request through one door.

`test_live.py` stands that arrangement up locally — the Worker's handler as a
bridge, the placeholder in the container — and asserts that every request a real
turn made carried the placeholder. Deployed, `wrangler secret put
OPENROUTER_API_KEY` is the only place the real one exists.

### 10.6 A restore quietly un-shares the shared directory

The one genuinely new failure mode the second principal introduces, and it is
invisible at the moment it happens.

`tarfile` extracting as a non-root user cannot set ownership, so everything a
restore writes comes back owned by whoever ran it; the `data` filter
deliberately strips setgid, so the directory stops fixing the group on what is
written *later*; and at the default `umask` of 022 a file lands mode 644. Each
of those is individually reasonable. Together they mean a restored fortress has
a harness directory the agent can read and cannot write.

Nothing fails at restore time. It surfaces one turn later, on a fortress that
worked perfectly before it was put away, as an agent that can read the anchor
and not update it — which is exactly the class of silent-state bug §10.1 was
about. `saves.regroup_harness()` repairs group, mode and setgid after every
restore, `server.py` and `play` both set `umask 002`, and `test_fortress.py`
asserts all three properties after the round trip. Deleting the repair call
fails that test.

Two smaller things fell out of building it:

- **`dfk report` was dispatched but never defined.** The port carried the
  `report)` case and the whole comment block above `cmd_report` and dropped the
  function body, so every call would have died with `cmd_report: command not
  found` — from inside the agent's one channel for saying the tooling is broken.
- **`dfeval` and `dfscreen` were vendored, not ported.** Both still pointed at
  `/opt/dwarf-fortress` and `/opt/dfkit`, so both exited immediately. `dfeval`
  is what `AGENT.md` tells the agent to fall back to *when `dfhack-run` dies*,
  which means a broken one would only have been discovered at the moment
  everything else had already failed. Both are now covered by `test_fortress.py`
  against a live fortress.
- **The session pruning was dead code.** `play` bounds both the scratch
  directories and the session transcripts at the last 20, because both now ride
  in every R2 snapshot — unbounded growth here is unbounded growth in the backup
  path. One `ls -1dt "$dir"/*/` did both, and `*/` matches only directories: pi
  writes each session as a *flat* `.jsonl` file, so the transcripts were never
  pruned at all. `ls` said so, on the stderr the line redirected to `/dev/null`.
  Sessions now get their own glob, housekeeping runs *before* the key check so a
  container with no model still tidies up, and `test_agent.py` seeds 25 of each
  and asserts 20 survive — which is testable precisely because it no longer
  needs a key.

### 10.7 What step 7 settled

**The container has no internet, and the agent needs OpenRouter.** This was not
in the plan and is the one thing that decided the shape of the step.
`enableInternet` is false, so the deployed agent could not have reached a model
at all. Three options: turn the internet on (a posture change, and the container
runs a shell the model drives), intercept TLS (needs a CA in the image — nothing
transparent about it), or the shape already proven here: a plain-HTTP virtual
host the Worker forwards, which is exactly what `saves.internal` does for R2.

So `pi` is pointed at `http://openrouter.internal/api/v1` — pi lets an extension
override a built-in provider's `baseUrl`, and the harness extension is already
loaded — and the Worker forwards `POST /api/v1/chat/completions` and
`GET /api/v1/models` to `https://openrouter.ai`. Everything the container can
reach is now on two lines of an allowlist.

**And that reopens §10.5.** With the Worker as the only route to OpenRouter, the
Worker could inject `Authorization` from its own secret and the container would
never hold a key at all — which is the one move that actually closes "the agent
can read the API key". It unwinds `place_api_key()` and belongs to a revision of
step 6, not here, but it is now cheap and it should be taken.

**Ordering, not existence, is what the turn runner gets wrong under test.**
Three orderings each had to be argued rather than assumed:

- The **claim precedes the spawn**. A spawn that precedes the claim is a turn
  that already exists by the time anything checks it.
- The **save precedes the release**. During a save the phase is not `playing`,
  so releasing first means a second request is refused with "no game is
  running" — and whoever reads that goes looking for a crash that never
  happened. Refusing with "a turn is already running" is the same refusal with
  a true reason attached. That refusal also has to be reached: `turn_started()`
  checks the *turn count before the phase*, because phase-first the save window
  answers "no game is running" no matter which order the save and the release
  are in. The ordering and the check order are one fix, not two, and the test
  only proves it if the fake save sets the phase to `saving` the way a real one
  does — with `playing` left in place it passes for the wrong reason.
- The **record precedes everything**. A turn is either visibly running or has an
  exit status; there is no third state, because the third state is a sessions
  tab showing a turn that ended a day ago.

That last one needs a sweep at startup, because a container that dies mid-turn
leaves a record saying "running" that nothing else ever contradicts — the same
silent-state family as §10.1. And it needed the restore path lifted out of
`launch()` to module level: with the sweep tested only by calling it directly,
deleting the *call* from startup broke nothing, which is a test that proves the
function exists rather than that it runs.

**Carry-forward is three records and no prose** (§8.3): what was asked, the exit
status, and the report the turn produced, most recent first, excluding turns that
never finished. The records are written by `server.py` and not by the turn
script, because a turn that dies cannot report its own exit status.

**A turn that ends WELL is the dangerous one.** `backup()` leaves the phase
`backed-up`, which is correct after DF exits and wrong after a turn's
checkpoint, because DF is still running and `backed-up` is a phase the Worker
reads as safe to stop. So the success path handed the next idle check
permission to kill a live fortress, and stopped `park()` — which requires
`playing` — from ever firing again. `save_after_turn()` now normalises any
outcome that reads as stoppable (`saving`, `backed-up`, `ready`) back to
`playing`; only `backup-failed` survives, because that one is holding work R2
lacks and wants a person. It went unnoticed because every unit test stubbed the
save out and the integration test's save *failed* — a green suite in which the
success path had never once executed.

**The provider override was verified, not assumed.** Pointing
`OPENROUTER_BASE_URL` at a local server that logs and returns 401, a real turn
makes exactly one request — `POST /api/v1/chat/completions`, with
`Authorization` — and no others; `--offline` accounts for the rest. So the
two-line allowlist is what pi was observed to need, the `env_keep` entry does
survive the sudo hop, and `pi.registerProvider` loads without a TypeScript
error. None of that had run before: the earlier bogus-key check left
`OPENROUTER_BASE_URL` unset and reached openrouter.ai directly.

**Nothing here spends money.** `PLAY_BIN=/bin/echo` puts a stub where the agent
goes, so `test_integration.py` drives the whole endpoint over real HTTP — 202,
the record, the report, the `=== exit N ===` marker, the release — with no model
in it. Five mutations of the runner each fail exactly one test.

### 10.8 What step 9 settled

The tiers of §9.4 turned out to be a plan for a suite that had already been
written a different way. Seven test files existed; what did not exist was
anything that ran them. `npm run check` was `tsc --noEmit`, every real recipe
was an eight-line `docker run` in the README, and the deploy that took the
service down had a fully green suite behind it. `scripts/check.sh` is the gate
those recipes should always have been, and its tiers are the source harness's —
sorted by **cost**, not by importance, so the thirty-second one is the one that
runs before a deploy.

**Porting `doctor` and `selftest` is mostly an exercise in what to leave.** One
fortress per container removes `.active`, `newfort`, `fort --switch`,
retirement, and the binding property test that was tier 1's centrepiece; the
narrative, chronicle, calendar and wiki checks belong to material this port
excludes on purpose. Of what remained, the largest share was *already covered,
and better* — the harness being read-only to the play user, the agent having
scratch of its own, and the scratch path being added search-last are all
asserted here, and the last of those behaviourally (write a scratch
`status.lua`; require that `dfk status` still answers) where the source only
grepped its own source for the flag it passes.

**`doctor`'s niche is the instance, not the image.** Everything the suite
asserts about the filesystem, it asserts about a freshly built image — and the
container a player reaches is not that. A save is restored into it out of R2 by
a process that is not the one that will play the game, and §10.6 is the standing
proof that a restore can quietly take the shared directory away. So `doctor`
checks by **doing**: it becomes `dwarf`, it becomes `agent`, and it writes a
file. It refuses to run as anyone but root, because the probe that cannot switch
user is the probe that records nothing and passes — the same shape as the source
suite's `su … && leak=` with its stderr thrown away. Tier 2 runs it against the
fortress `test_fortress.py` has just restored, which is exactly the state a
player arrives at.

**The tick check earned its place immediately.** "Can the fortress survive time
passing" was the one genuinely uncovered invariant, and on its first run it
failed — against a fortress that was fine. `dfk run` unpaused once and then only
watched. DF re-pauses itself on any announcement, and a freshly loaded fortress
always has one waiting ("You have arrived", the weather clearing, a job
cancelled for want of a barrel), so the verb spent its whole window watching a
paused game and reported `TIME DID NOT PASS`. The source harness's own turn logs
show the same failure in front of a player: the very first tool call of the
session on 9 Sep, `16800 -> 16800`, on a fortress that was in perfect health. It
now re-unpauses whenever the clock has not moved since the last sample — which is
what the source's own doctor had always done in its five-round loop, and what the
port dropped by writing the wait as a wait.

Grepping those logs to check that claim turned up a **second** `TIME DID NOT
PASS`, with the opposite cause: `the fortress moved -364785 tick(s) [400705 ->
35920]`. `cur_year_tick` counts *within* the year and resets on 1st Granite, so a
run that crosses New Year's watches the clock go backwards — its wait loop can
never reach a target past the boundary, so it burns the full window and then
reports failure about a fortress that has just lived through a year. `tick.lua`
now returns `cur_year * 403200 + cur_year_tick`, a number only ever compared with
itself. Both harnesses had it; both are fixed.

The same run found `dfk cancel` printing its usage and exiting **0**, so a
caller checking the status read a usage error as a successful cancellation of
nothing. All three bugs were in code that had been reviewed, ported deliberately,
and never once asked whether it worked.

**One thing this hands to step 10.** The re-unpause makes `dfk run` *insist*:
for up to `days * 60 + 200` rounds it will keep setting the game running every
time the clock stalls. That is correct against DF's own announcements and wrong
against a person — on the shared save, a player who pauses through the screen
mid-turn is now in a fight with the agent, and the agent wins. The old code lost
that fight silently, so this is not a regression; it is the pause question made
concrete. Step 10's protocol has to say who holds `pause_state` and how `run`
tells DF's re-pause apart from the player's, because `run` now contests it.

### 10.9 What step 10 settled

**The lock is x11vnc's, not ours.** The obvious implementation was to parse the
RFB client stream in `server.py`'s proxy and drop `KeyEvent` and `PointerEvent`
while passing `FramebufferUpdateRequest` — a message-boundary parser that has to
stay correct against every extension noVNC negotiates, in the one code path
between the player and their game. x11vnc already has the feature: `-R viewonly`
toggles input for every connected client at once, over its remote-control
channel, and it was worth proving rather than assuming. The spike drove a real
RFB client against a real DF and asked *the game* where its mouse was:

| | |
|---|---|
| input open | pointer moves — `30,19` |
| `-R viewonly` | the **same live client** cannot move it — `30,19 -> 30,19` |
| while locked | a full framebuffer request is still answered — 4,096,016 bytes |
| `-R noviewonly` | the same live client has its input back — `30,19 -> 110,49` |

Both directions on one connection, because a lock that cannot be lifted is a
fortress the player never gets back. The first attempt appeared to fail that
last row; the cause was the test client, which stopped draining its socket and
was dropped by x11vnc. Worth recording, because it is a real property of the
protocol: **a VNC client that stops reading stops being a client.**

**Drop the player's input; do not queue it — §2.3 is amended.** That section
said to queue it and say so on the bar. It is wrong, and for the reason this
document keeps returning to: a click is recorded against *the screen that was in
front of the player when they made it*. Replaying it onto whatever the agent
left behind is not preserving their intent, it is manufacturing a different one
and attributing it to them. What survives from §2.3 is the visibility half — the
banner comes from the server's lock state, and the page polls once a second
while a turn is running so it lands with the freeze rather than fifteen seconds
after it.

**The page's `rfb.viewOnly` is a courtesy, and the container is the boundary.**
The page sets it, because it is instant and it stops noVNC drawing a cursor that
does nothing. It is not the lock. A tab can be stale, backgrounded, or simply
wrong, and enforcement never leaves the container. `/api/screen/take|drop` is
loopback-only for the same reason in the other direction: a browser tab that
could drop the lock could drop it mid-sequence, which is the exact collision the
lock exists to prevent, arriving through the door marked "safety feature".

**The lock's lifetime is the turn, and `turn_finished` enforces it.** A turn that
dies mid-sequence — crash, timeout, killed container — would otherwise leave the
player locked out of their own fortress, with the game paused and nothing left
running that knows to let go. So the release is in the same place that counts
the turn down, and it runs whether or not the turn remembered to.

**Who owns the clock is one word, decided in one place.** §10.8 asked how `dfk
run` could tell DF's re-pause from the player's. It cannot, and it does not have
to: D2's ownership rule answers it without forensics. `Game.status` publishes
`timeOwner` — `player` while any browser is connected, `agent` otherwise — and
`dfk run` asks. Under `agent` it behaves as it always has: close the menus,
fast-forward, unpause, insist through DF's re-pauses, pause at the end. Under
`player` it does none of those things. It watches, and reports what the player's
fortress did in the meantime.

It re-asks every three seconds rather than deciding once, because a tab can open
or close in the middle of a run; the regime is a property of the moment, not of
the invocation.

**The end-of-run pause was the one that would have bitten first.** Every `dfk
run` ended by pausing the game — correct for an unattended fortress, which
otherwise drifts and bills, and simply wrong with a person at the screen: their
game would stop dead every time the agent took a turn, with no explanation. It
now hangs off the same flag as the rest.

And under `player`, a paused game is no longer waited out for the full window.
Thirty stalled samples is about ten seconds, and everything after that is
minutes spent to learn something already true. The verb exits **4** — its own
status, so a caller can tell *"your fortress is frozen"* from *"a person is
holding it"* — and says so in words: `NO TIME PASSED, AND THAT WAS NOT THE
AGENT'S CALL`.

**And the test that proved the wrong thing first.** The tier-2 check for the
co-play regime stands up a stub server saying `timeOwner: player`, then runs
`dfk run` against the live fort. Written with aiohttp, on the test's own event
loop, it passed — while proving the opposite of what it claimed. Every verb in
that file is a blocking `subprocess.run`, so the loop is frozen for the whole
call and the stub cannot answer the request `dfk` makes: the query timed out,
`dfk` fell back to *nobody is watching*, and three checks written to catch the
co-play regime exercised the solo one. It surfaced only because the assertions
were about `pause_state` rather than about the verb's own output — the game
disagreed with the test. The stub now runs in a thread. Anything a blocking
subprocess has to reach cannot share a loop with it.

**What is still gated.** `dfk gui` and `dfk trade open|request|goods` still
refuse. The lock they were waiting for exists now, but the question the P0 spike
was actually asked — whether `xdotool` plus `gui.click_here()` can *drive* a DF
menu under x11vnc — is a different question from whether the player's hands can
be taken off it, and only the second one has been answered. That is step 11.

**Where the lock is actually enforced, and why it is enforced twice.** The
container refuses `/api/screen/take|drop` from anything but loopback. That check
rests on an assumption I cannot test from here: that Cloudflare's proxy does not
dial the container from `127.0.0.1`. If it does, the check is vacuous and any
signed-in browser could drop the lock mid-turn — handing itself a keyboard while
the agent is halfway through a menu, which is the exact accident the lock exists
to prevent. So the Worker refuses those two paths outright, before the request
reaches the container at all. That refusal does not depend on any fact about the
networking, and `tsc` checks it at tier 0. The loopback test stays as the second
layer. `/api/status` is untouched, and it is where the browser reads the lock.

### 10.10 What step 11 settled

**The P0 spike, answered.** With a real VNC client connected and draining, and
the screen lock held, both press mechanisms drove a live DF menu:

| mechanism | what it is | under x11vnc + lock |
|---|---|---|
| `xdotool mousemove` + `gui.click_here()` | real pointer, then click where it is | works -- `hovering cell 69,1` then `focus: dwarfmode/Stocks` |
| `gui.click_label()` (pure Lua) | writes `gps.mouse_*`, then clicks | works -- `activated "Stocks" at 69,1` |

The reason is simple once seen: `-R viewonly` gates input *inside x11vnc*, on
the path from the RFB socket to XTEST. It does not disable XTEST, so a local
process injecting pointer events is unaffected. The lock and the aiming are on
different sides of the same door.

Checked, in the same breath, that the lock is held *while* the verb presses --
polled from outside the verb, mid-run: `MID-VERB holder=agent viewonly:1`, and
`holder=None viewonly:0` after. Taken-and-dropped-around-the-press is a weaker
claim than held-during-it, and only the second one is worth anything.

**The lock spans the verb, not the click.** `dfk gui flow a b c` takes once.
Otherwise a player whose game was running gets paused and unpaused between every
step of a sequence, which is worse than being locked out once and told about it.

**Resetting to the top level on take was wrong, and shipping it would have made
the trade path impossible.** The first version pushed DF back to the map before
every press, on the reasoning that the agent should not click into a menu the
player left half-open. But `dfk trade open` exists precisely to leave the depot
sheet up for the next verb, and the reset closed it -- the second verb then
reported, correctly and uselessly, that the control it wanted was not on screen.
Caught by trying the sequence rather than by reading the code.

What replaced it: screen verbs **chain**, and a verb that starts from something
other than a top-level screen says so (`NOTE: starting from title/Settings...`).
The risk that bought the reset is already covered -- a labelled click that cannot
find its label reports the focus it *did* find, so a press into somebody's stray
menu fails loudly with the evidence attached.

The cost of that choice, and it is a real one: the lock spans a verb, not a
sequence. Between two chained verbs the lock is off, so under co-play the player
has the screen back -- including the sheet the agent left up -- for however long
the model takes to decide on its next verb. Nothing corrupts; the next verb finds
whatever the player did and fails honestly. But anything that must not be
interrupted belongs in a single `dfk gui flow`, which holds the lock across all
of its steps. One visible side effect: after a successful `dfk trade open` with a
player connected, the next `dfk run` returns 4 and reports the player is most
likely in a menu. It is the agent's own menu. The message hedges rather than
claims, so it is not wrong, and it is not worth code to distinguish.

**A verb that fails resets; a verb that succeeds does not.** Handing the player
their input back inside a half-worked menu nobody meant to open is the exact
accident the lock exists to prevent, and DF does not tick while a sheet is up,
so the next `dfk run` would sit in it too.

**Fail closed.** If the lock cannot be taken -- no server, or it will not answer
-- the verb presses nothing, exits 3, and says `It did NOT happen`, which is the
old gate's message and the old gate's strength. That is also the state the
fortress test rig is in permanently (no server), which is why the refusal path
is checked there and the success path in `test_integration.py` 5c.

**A 409 can only be this turn's own leftovers.** The holder is only ever
`agent`, and the server runs one turn at a time, so a lock already held means an
earlier verb died without dropping. Reclaim it -- but say so, because that is a
verb that stopped halfway through a menu.

**Window lookup by name, not by pointer.** `gui_hover` found DF's window with
`xdotool getmouselocation`, i.e. *whatever is under the pointer*. At `/opt`
nothing but xdotool moves the pointer; under co-play the player parks it wherever
they like, and on the root window the geometry read back is the display's rather
than the game's. Here those are the same numbers -- DF is fullscreen at 0,0 --
which is exactly the coincidence that breaks on the day the window size changes,
the same day the hardcoded margin broke. Now: `xdotool search --name '^Dwarf
Fortress$'`, with the old lookup as fallback.

**What is still unproven.** `dfk trade open` against a caravan actually at a
depot. The fixture fortress has none (`no caravan is on the map`), so the verb
was only ever seen failing honestly -- which it did, naming the focus it reached
and returning to the map. The mechanism underneath it is the same
`gui.click_label()` proved above; the sequencing is not covered.

### 10.11 What step 12 settled: a phone could not press anything

The player asked for the site to be installable on a phone, with "mobile inputs
properly sent to the game", and then said what was actually wrong: taps on the
screen did nothing, including on controls far too big to be missing.

**Two separate bugs, both in the touch path, neither of them about aim.** DF
knew exactly where the finger was every single time -- `gps.mouse_x/mouse_y`
reported the right cell in every failing trial. Nothing was mis-scaled and
nothing was off by a row.

**One: a press and a release in the same instant are invisible to DF.** DF reads
the mouse button state once a frame. A person holds a mouse button for something
like a tenth of a second, so this has never mattered in eighteen years of the
game being played with a mouse. noVNC synthesises a tap as `_handleMouseButton`
down immediately followed by `_handleMouseButton` up, both in the same call
stack and the same TCP write, and x11vnc replays them through XTEST with nothing
in between -- so DF never observes the button down at all.

Measured against the `Settings` control on the title screen, with the pointer
verified on cell 79,42 before each attempt, five attempts per hold:

| hold | activated |
|---|---|
| 0 ms | 0/5 |
| 5 ms | 0/5 |
| 10 ms | 4/5 |
| 15 ms | 5/5 |
| 20 ms and up | 5/5 |

Hover turned out to be irrelevant: 300 ms of hover followed by a zero-length
click still did nothing, and a zero-hover click held for 80 ms worked. It is the
hold, and only the hold. Confirmed end to end through the real page and the real
socket: a tap did nothing, `page.mouse.click()` (which Playwright sends with a
0 ms delay by default) did nothing, and the same pixel with `{delay: 100}`
opened the settings screen.

The fix is in `app.js`, not in noVNC: `_handleMouseButton` is wrapped so a
release waits until its press has been on the wire for `HOLD_MS` (80 -- one
frame at 12fps, and imperceptible to a person). Everything goes through one
promise queue so a second tap cannot overtake the first tap's pending release
and leave the button stuck down. Wheel buttons are exempt: noVNC sends those as
instant pairs too, they already work, and queueing them would make a two-finger
scroll crawl. A real mouse is untouched -- its press and release are already
further apart than this -- so the only clicks that change are the ones that were
being dropped.

**Two: noVNC drags a second tap onto the first one.** It snaps two taps within
50 pixels and one second of each other onto the same spot, so that a double-TAP
arrives as a double-CLICK. The 50 is measured on the page, which is right only
while the game is drawn at its own size. Scaled to a handset, DF's 1280x800 is
390 px wide -- one row of the game is 3.7 page pixels, so 50 page pixels is
about 14 rows and 20 columns. Measured: tap a cell, wait 300 ms, tap another ten
rows away, and DF's cursor is on the *first* one. Tapping down a menu quickly
put every click on the top entry.

The fix keeps noVNC's rule and its number and only measures them in the right
space: 50 pixels *of the game*, so a phone behaves like a screen at 1:1. A
capture-phase listener clears `_gestureLastTapTime` when the two taps are
genuinely far apart, which is what noVNC's own check reads. Verified in both
directions -- taps 10 rows apart now land where aimed, and taps 2 rows apart
still snap together, so double-click still works.

**`touch-action: none` ships alongside but is not the fix.** noVNC's own page
has it and this one dropped it by using `core/rfb.js` directly instead of
noVNC's UI. Without it the browser may treat a touch on the game as a page
scroll or a double-tap zoom, and on iOS a long press -- which is how you
right-click -- raises the selection magnifier. It has to be on the canvas;
`touch-action` does not inherit.

**The PWA half, and one trap in it.** Manifest at the root, real PNG icons
(192, 512, maskable, plus an `apple-touch-icon`), `display: standalone`,
`orientation: landscape`, `viewport-fit=cover` with `env()` insets on the
header. Three decisions worth the ink:

- **No service worker.** Chrome's current install criteria do not ask for one,
  and this page has a standing rule that its markup and its code redeploy
  together -- which is why `/assets/` is served `no-cache`. A worker that cached
  `app.js` would hand a browser new markup with its own stale code, the exact
  bug that rule exists to prevent. The smoke test asserts there is no worker
  registered, so adding one has to be a deliberate act with an argument
  attached.
- **The manifest and its icons are fetched WITHOUT the session cookie.** Not a
  choice the page makes: a browser fetches a same-origin manifest, and every
  icon named in it, with credentials omitted. Behind the session check those
  requests get a 303 to `/login`, the manifest never parses, and the page is
  simply not installable with nothing in the browser to say why. So five paths
  answer to anyone: the manifest and the four icon files.
- **AND AN UNAUTHENTICATED PATH THAT FORWARDS TO THE CONTAINER BOOTS THE
  CONTAINER.** The first implementation answered those five by handing the
  request to `env.FORTRESS.getByName(...).fetch()`, which is how every other
  path is served. That call goes through the Durable Object, and a DO fetch
  *starts the container* -- so anyone who found the hostname could boot a
  fortress, and hold one awake against `sleepAfter`, by polling an icon,
  without ever signing in. It was visible in the `wrangler dev` log before it
  was reasoned about: each unauthenticated icon request sat for 20-100 seconds
  trying to start DF and then 500ed. The Worker now holds the bytes itself, in
  a generated `src/pwa-assets.ts`, and an unauthenticated request reaches the
  DO exactly as often as it did before this feature existed, which is never.
  The cost is two copies of five files, so `scripts/check-pwa-sync.mjs` (tier
  0) hashes both and fails if they drift -- forget to re-run
  `scripts/make-pwa.mjs` after changing the icon and phones would install one
  mark while the page shows another, with everything green.

  Measured against `wrangler dev`, unauthenticated, with the local container
  deliberately unable to start: the manifest and all four icons return 200 with
  the right content types and byte-identical bodies, in milliseconds; `/`,
  `/assets/app.js` and `/assets/style.css` still 303 to `/login`; `/api/status`
  and `/websockify` still 401; and `docker ps` shows no container was created.
  That last line is the actual assertion -- the 200s only prove routing, and
  the whole point of the change is what did *not* happen.
- **The manifest is served from the ROOT.** A manifest's default scope is its
  own directory, so one served from `/assets/` would scope the installed app to
  `/assets/` and open every real page in a browser tab. `scope` is also set
  explicitly; the two agreeing is what keeps that shut.

**And fullscreen was taking the tabs with it.** The player reported it from a
phone: the touch fixes worked, the game was playable, and the Fortress/Agent
tabs were nowhere on screen. `#screen.requestFullscreen()` is the obvious
reading of "make the game bigger" and it is wrong -- a fullscreen element is the
*only* thing drawn, so the header, and with it the only route to the agent, was
simply not rendered. What made this a real fault rather than a corner is that on
Android fullscreen is not an occasional flourish: it is the only way to be rid
of the browser's own bar in landscape, so it is where the player lives. The
document is fullscreened now instead of the game, and the button toggles,
because Android's way out is a swipe most people do not know. The check is on the Agent
tab being REACHABLE -- the complaint -- rather than on which element is
fullscreen, which is the implementation.

And the first version of that check passed the broken build. It measured the
header with `getBoundingClientRect`, and a fullscreen element is promoted to the
**top layer**: it paints over everything while leaving every other layout box
exactly where it was. The header measured 38 px tall at y=0 and was completely
invisible. Geometry cannot see the top layer. The check asks
`document.elementFromPoint` at the centre of the tab instead, which is both what
a thumb is asking and the only question with an answer. Against the old code it
now says `the Agent tab cannot be touched in fullscreen: div is over it` -- and
also that the fullscreen button itself could not be clicked, so there had been
no way back out from the page at all.

The header also pads itself by `env(safe-area-inset-top)`. `viewport-fit=cover`
draws the page edge to edge, and an installed copy on Android keeps the system
status bar; without the inset the bar would sit on top of the tabs. And below
500 px of viewport height the header slims from 38 px to 32 px, because a phone
in landscape has about 360 px of height and DF wants all of them.

Also: the fullscreen button hides itself where `requestFullscreen` does not
exist, which on an iPhone is everywhere. Installing to the home screen is what
gives the page the whole screen there.

**And then the header left the screen on a real phone.** The player installed
it, and reported that the tabs were there until the game connected and then were
not. Nothing reproduced: not at any emulated viewport, not in standalone, and
neither mechanism that can hide an element without moving its box -- a
fullscreen top layer, and `focus()` scrolling the page -- could be made to do it
here. Cloudflare confirmed they were on the current build (the live instance was
created 21 seconds after the deploy, running application version 12), so it was
real and invisible from this end.

What settled it was making the page report its own geometry -- viewport, visual
viewport, display-mode, the header's box, what `elementFromPoint` finds over the
Agent tab, the fullscreen element, the safe-area insets -- in a line along the
bottom edge, and asking for a photograph of it. The probe shipped, answered the
question in one screenshot, and was deleted; what it said was:

    win 879x360  dm=standalone  vv 879x360@0  body 416  scrollY 32
    hdr 0,-32 879x32   tab 106,-29 58x26 hit=none   cv 132,0 614x384

**`body 416` in a 360 px viewport.** In a standalone PWA with
`viewport-fit=cover`, Android reports the dynamic viewport as the whole SCREEN,
system bars included, while `innerHeight` is the part that can be shown. So
`height: 100dvh` -- the obvious way to say "as tall as the screen" -- made the
page 56 px taller than the phone could display. Then the `focus()` on connect
did the rest: focusing an element scrolls it into view, the 384 px game could
not fit in 360, and the browser scrolled until the game's top edge reached the
top of the viewport, carrying the header exactly its own height off the screen.
`scrollY 32` against a 32 px header is the whole bug in two numbers.

Both links are cut. The page takes its height from an `--app-height` set from
`innerHeight` (`100dvh` stays only as the fallback until the script lands), and
the canvas is focused with `{preventScroll: true}` -- noVNC's own `focus()` is a
bare `canvas.focus()`, so the page focuses the canvas itself. Either fix alone
would do; both are there because focus is not the only thing that can scroll a
page, and nothing should be able to move this one.

The lesson is about the instrument, not the CSS. Three rounds of hypotheses died
against an emulator that could not hold the fault: `dvh` and `innerHeight` agree
in Chromium and there is no way to make them disagree -- `Emulation.setSafeAreaInsets`
does not exist in this build, and overriding `screenHeight` does not move `dvh`.
The tier-3 check that now guards this can only see whether the fix is still
WIRED -- that the page takes its height from the variable rather than from dvh.
It says so in its own comment, because a check that cannot fail must at least
not be mistaken for one that can.

**The keys a phone cannot type.** A soft keyboard has no Escape and no arrows,
and DF needs both -- Escape backs out of every screen, w/a/s/d move, Space
pauses -- so they are buttons in the margin beside the game, all of them on the
left, within reach of the hand that is not doing the tapping. The margin is
free: DF is 1280x800 and a phone in landscape is far wider than 1.6:1, so the
picture is limited by height and noVNC was already drawing bars either side.
`#screen` keeps a matching inset on the right, where there are no buttons, so
the picture stays centred on the phone -- which costs nothing, because the width
that would free could not make a height-bound game any bigger. The rail width is
that slack, computed rather than guessed --
`clamp(56px, (100vw - (--app-height - 32px) * 1.6) / 2 - 8px, 132px)` -- because
a fixed 64px wasted half the margin on a wide phone and clipped the d-pad off
the screen edge on a narrow one. Nothing has to tell noVNC: it re-scales from a
`ResizeObserver` on its own container, so changing `#screen`'s width is enough.
`sendKey` is a no-op while `viewOnly`, so the agent's screen lock reaches these
buttons without their knowing anything about it, and a press is held for the
same `HOLD_MS` as a tap, for the same reason -- with the bonus that X's own
auto-repeat then scrolls the map under a held thumb.

Two claims, and they are different in kind, so they are checked differently.
**The mapping** is DF's: every button carries a `data-bind` naming a DF action,
and the tier-3 check reads `data/init/interface.txt` out of the container and
compares, so a rebind or a wrong guess fails in CI rather than under a thumb.
It caught the guess this feature started from -- down-a-level is `c`, not `v`.
**The pipe** is checked by pressing Escape for real and asking DF: tap into
`title/Settings`, press Back, and DF must say `title/Default`. Both were proved
capable of failing, against a container with a wrong binding and a zeroed keysym
bind-mounted over the real ones: `Move up sends KEY:q but DF binds CURSOR_UP to
KEY:w` and `the Back button did not close the screen (focus title/Settings)`.

**What is still unproven.** Everything above was measured against Chromium with
touch emulation, not against a physical handset -- and the iOS-specific parts
(the home-screen launch, the separate cookie jar, the selection magnifier) have
no test at all. The hold table was measured against an idle title screen, so 80
ms is one frame at DF's 12fps floor and not a measurement under load; a large
fortress renders slower, and if taps start being dropped in a busy fort the
first thing to try is a larger `HOLD_MS`. The next wall is also untouched: soft
keyboards have no Escape and no arrows, and DF needs both.

---

## 11. Several fortresses in one container

**Scoping, 10 Sep 2026.** §2.1 cut the entire multi-fortress lifecycle on the
premise that Sky Fortress hosts *one game per container*. The premise is wrong,
and it was wrong on the day it was written. The real shape is `/opt`'s: **one
*active* fortress per container, several on disk, and agent state that belongs
to a save rather than to the container.** This section scopes the correction.

§2.1 is left in place and marked amended rather than deleted — the reasoning it
records is still the reason `embark` and `newfort` do not port, and only the
premise underneath it changed.

### 11.1 The premise was already half-false on disk

Two facts in the shipped code, neither of them a plan:

**Every save on disk already rides in every snapshot.** `saves.SAVE_DIRS`
archives `userdata/Bay 12 Games/Dwarf Fortress/save` — the whole tree, not one
folder. A second fortress needs no storage work at all; it is backed up and
restored today, correctly, by code that was never told it might exist.

**Nothing in the production path loads a fortress.** `Game.start()` runs
`./dwarfort` and that is the end of it; DF comes up on the title screen.
`dfkit/loadstep` — the one unattended path through that screen — is called by
`test_fortress.py` and `test_live.py` and by nothing else. So in the deployed
system the *player* already chooses which fortress is loaded, by clicking
DF's own "Continue Active Game" over VNC.

Multi-fortress is therefore not a feature to add. It is a property the
deployment already has, which the harness's state layer does not model.

### 11.2 What happens today when the player loads a second fortress

The gate holds, and that is the good news. `util.check_site()` binds
`harness/site` to the loaded game's `(id1, id2, site)` the first time it sees
one, and refuses afterwards on any mismatch:

> `DFKIT-ERROR: wrong fortress loaded. The harness state describes "%s", but the
> game has "%s" loaded. Acting now would read one fortress and write its state
> into the other's files.`

16 of the 29 `dfkit` Lua scripts route through `require_fort()` (`util.lua`
defines it and `sitecheck.lua` only mentions it). On the bash side exactly two
verbs call `require_site` for themselves — `dfk run` and `dfk pending` — and
`dfk run` gates *before* it calls `jobwatch`, deliberately, so the job feed
cannot be written into the wrong fortress by a verb that fails a step later.

So nothing silently writes A's *state* into B. Five things are still wrong:

1. **It is unrecoverable.** There is no rebind verb. Once the binding and the
   loaded game disagree, the entire executive core refuses until someone edits
   `harness/site` by hand — and the only principal in the container who can is
   the agent, via `bash`, which is precisely the actor the gate exists to stop.
2. **A turn is admitted anyway.** `start_turn` checks the phase and the turn
   counter and nothing else. The turn spawns, spends a model call, hits
   `DFKIT-ERROR` on its first verb, and lands in the sessions tab as a harness
   failure. The player is told nothing about the actual cause, which is that
   they loaded a different fortress.
3. **The UI cannot name the fortress.** `Game.status()` reports `phase`,
   `viewers`, `turns`, `timeOwner`. `dfhack.probe()` carries `fort` as a
   *boolean*. Nothing anywhere reports *which* fortress, so the disagreement is
   invisible until a verb refuses.
4. **Half the gating is by arrangement rather than by construction.** `jobwatch`
   writes `state/jobfeed.txt` and `state/jobsnap.txt` and calls no gate itself;
   `dfk run` covers it, `dfk raw dfkit/jobwatch` does not, and the agent has
   `dfk raw`. The whole quickfort surface is the same shape: `dig`, `build` and
   `chop` reach `quickfort run` ungated, and are protected only because each
   first reads the anchor or finds a spot through a Lua verb that *is* gated.
   This is /opt's I2 — *no state is written before the gate* — satisfied by
   call-order rather than by code.
5. **`dfk apply`/`undo` with explicit coordinates is not protected at all.**
   `cmd_apply` calls the gated `dfkit/where` only when no position is given, so
   `dfk apply <blueprint> 10,20,30` runs `quickfort` against whatever fortress
   happens to be loaded, with no binding check anywhere in the path. Unlike the
   four above, this one changes the *world* rather than the harness's files, and
   it is live today.

**Done (step 3.)** -- 4. and 5. are closed, and closed by *reversing the
default*. One `case` in `dfk`, above the dispatch, gates every verb; the
exceptions are a written list with a reason each (`help`, because it must answer
when nothing works; `screen`, because it talks to the server and `dfk screen
drop` has to work when everything else is refusing; `gui`, because the *reads*
are how the agent discovers there is no fortress; `raw`, because gating the
escape hatch would be theatre -- see §11.5's floor). `jobwatch` calls
`require_fort()` for itself. That the list is a list, rather than a per-verb
accident, is the point: a verb added next month is gated before anyone thinks
about it.

Two predicates, not one, because a press is not a write:

- `require_site` -- refuses the wrong fortress **and** the absence of one. Every
  fortress verb.
- `require_site_or_none` -- refuses only the wrong fortress. The interface
  presses (`gui hover|pick|dismiss|building|flow|click`). With no fortress
  loaded there is no `fortpath()` in the path and no map to change, so the
  hazard is absent by construction; refusing there would protect nothing (the
  same controls are reachable through `raw`) while making the title screen
  undrivable -- and driving the title screen is how the screen lock is tested at
  all. This split is not a convenience: the strict predicate was tried first and
  broke four checks that were measuring something true.

What makes this a measurement rather than a claim: the tier-2 sweep reads the
verb list **out of `dfk` itself** and runs every non-exempt verb against a
running DF with no fortress, with the arguments that made three of them
dangerous (`dfk apply library/dreamfort.csv 10,10,10` and its kin). The
allowlist is hardcoded in the test, in the opposite direction, so widening
`dfk`'s list without saying so fails the check. Deleting the gate makes the
sweep fail as it should -- `blueprints`, `build` and `top` return **rc=0** at
the title screen, `top` having closed six screens; `apply` and `undo` refuse
only in quickfort's own words, from inside the tool, which is the wrong place
for the answer to come from. Dropping `gui` from the allowlist blinds the agent
in the same run.

Cost, measured in a container with a fortress loaded: `dfk status` 0.048-0.108s
without the gate, 0.116-0.210s with it -- one extra `dfhack-run` round trip,
about 60ms, which is nothing at the pace a turn runs.

### 11.3 Quit to title: DF has the path, and "not possible" was about us

`LIFECYCLE.md` records C4 — quit to title — as **not possible**, and that has
been carried forward as a fact about the game. It is a fact about the *harness*:
DF ignores interface keys fed through `dfhack-run` in fortress mode, so there
was no menu the agent could drive, and `dfk load` restarts DF for that reason.

DF's own binary says otherwise for a person at the keyboard:

```
Save and continue playing
Save and return to title menu
Abandon the fortress to ruin
Retire the fortress
Retire at this location
```

and `df.viewscreen_game_cleanerst` exists in 53.16 to tear a loaded world back
down.

**Settled, 10 Sep 2026, and `container/test_switch.py` is the record.** Both
questions were open when this section was written; both were walked in a real
container against the fixture fortress, and both are yes:

```
PASS  a real Escape opens the fortress options menu  -- dwarfmode/Options
PASS  the options menu carries "Save and return to title menu"  -- (79, 25)
PASS  the real cursor pressed it
PASS  DF reaches the title screen  -- title/Default
PASS  DF did not restart to get there  -- pid 17
PASS  the fortress loads again from that title screen
PASS  still the same process, either side of the round trip  -- pid 17
PASS  the fortress that came back is the one that left
PASS  the binding still matches the loaded game
```

The whole round trip — fortress, options menu, save, title screen, load, fortress
— happens inside **one DF process**. The pid is asserted rather than assumed,
because "no restart" is the entire claim: a switch that kills DF needs `park()`'s
deliberate-kill flag and a phase of its own, and a switch that does not needs
neither. It does not. **§11.7's conditional resolves to the easy branch.**

Three things the walk turned up that no amount of reading would have:

**The player's key is a real key.** `xdotool key Escape` puts an event on the X
server exactly as x11vnc does for a browser, so the test drives the player's own
path rather than a stand-in for it. `simulateInput` — what "not possible" was
about — still does nothing in fortress mode.

**The save folder forks once, then stops.** DF's save panel offers up to three
choices, and which ones depends on the save. Leaving a freshly *restored*
fortress, only `Save to new timeline` and `Save to new folder (same timeline)`
are offered, so the fortress lands in a new folder (`region1`, beside the
fixture's own). Leave it a second time and `Save to this timeline` has appeared.
Why the first is different is not established; what is established is that the
folder count stops growing, which is the part §11.8's archive cost cares about.
And it is another argument for §11.4's derived key: **the folder a fortress is
in is not its identity, and changes underneath it.**

**A branch is the same fortress.** `sitecheck` says `SITE-OK` across the round
trip — the new folder carries the same `(id1, id2, site)`, so the harness treats
a timeline branch as the fortress it branched from. That is the right answer,
and it is what keying harness state on identity rather than folder buys.

#### The one thing that cannot drive this menu is `dfk gui click`

`dfk gui pick` — real cursor, `xdotool mousemove` then click where it landed —
drives the options menu. `dfk gui click <label>` does not, and the way it fails
is worse than failing:

    DFKIT-ERROR: found "Save and return to title menu" on row 25, but no
    control there produced the expected result (tried columns 79,111,114,117)

The press had landed. The submenu was open. `gui.activate()` verifies a click by
looking for a change, and the module's own NOTE records why it can only look at
`focus()` — the rendered tile buffer does not refresh mid-script, so a script
that clicks and re-reads the screen reads stale tiles. DF 53's fortress menus
change the *panel* without changing the viewscreen, so a press that worked is
indistinguishable from a press that hit nothing, and the agent is told its click
did not land when it did.

Worse, it then kept pressing. Columns 111, 114 and 117 are not controls; they
are the `X::X::X:` of the terrain drawn *behind* the panel, picked up by a
candidate scan that ran across the whole row. Clicking them closes the player's
menu. **Fixed here**: candidates are now bounded to the box the label is drawn
in (`panel_span`), which on this row leaves exactly column 79, and the failure
message now says what was actually observed — the viewscreen did not change,
that is all one frame can see, go and read `dfk gui screen`.

The verification itself is not fixed and cannot be from inside one invocation.
The shape that works is the one `dfk gui flow` and `trade_open` already use:
one click per invocation, with the next invocation reading the refreshed screen.
Anything that drives DF's panel menus — a fortress picker, if §11.4's optional
one is ever built — has to be sequenced that way rather than through
`gui click`.

### 11.4 The design: observe the switch, never perform it

At `/opt`, `.active` is a file the harness **writes**, because `dfk load` was
the only thing that could load anything. Here the player has the title screen,
so `.active` must be something the harness **reads off the running game**. That
inverts the whole mechanism, and most of what §2.1 cut stays cut:

- **Identity is already computed.** `util.site_identity()` returns
  `(id1, id2, site, name, world)` from the loaded game. That tuple is the key,
  and it is read from the game rather than from a file that could disagree with
  it. There *is* still a file — see §11.5 — but its semantics are reversed from
  `/opt`'s: it is written from what was observed, for the length of one turn,
  and is never read to decide what to load.
- **The agent never switches fortress.** Not a policy, a consequence: switching
  is a screen-path act against a screen the player owns, and it would silently
  change what every subsequent verb in the turn is talking about.
- **A fortress picker in the UI, if wanted at all, is a screen-path verb** under
  the existing lock, driving whichever of §11.3's two paths turns out to work.
  It is not required for multi-fortress to be correct; it is convenience for a
  player who would otherwise use DF's own menu.

`fortpath()` un-degenerates back into a resolver, and the layout mirrors
`/opt`'s minus the narrative files, which stay out per the scope constraint:

```
harness/
  forts/<key>/site           the binding, as today, one per fortress
  forts/<key>/state/         anchor, jobfeed, jobsnap, cursors
  forts/<key>/turns/         turn records and logs
  forts/<key>/sessions/      pi transcripts
  forts/<key>/scratch/       per-session script scratch
  forts/<key>/retired        marker; records kept, never deleted (C6)
```

No `chronicle.md`, `narrative.md` or `playbook.md`. **`<key>` should be derived
from identity, not from a name the player types** — a typed name is a second
record of which fortress this is, and §11.2 is a section about two records
disagreeing. Whether the UI later shows a friendlier label on top of the key is
open, and worth deciding rather than defaulting.

### 11.5 The turn must pin its fortress for its whole life

This is the one genuinely new hazard, and it is created by the fix rather than
by the bug. Today, a player who switches fortresses mid-turn breaks the turn
loudly: the binding mismatches and every verb refuses. With a per-fortress
resolver, the same switch makes `fortpath()` quietly start resolving into B's
directory halfway through a turn that has been reading and writing A's — which
is worse than what it replaces, and is exactly the failure mode this section
exists to close.

**Who can actually get there, though, is not the player.** Every switch goes
through the title screen, and in that window `isMapLoaded()` is false, so
`require_fort()` refuses before any resolver is consulted. That is measured, not
argued — `test_switch.py` stops at the title screen and runs a gated verb:

    PASS  a gated verb refuses in the window between two fortresses
          -- ['DFKIT-ERROR: no fortress is loaded']

A player's switch therefore kills the turn while B is still unloaded, and the
turn is gone before a verb could write into B's directory at all.

The actor that *can* reach the wrong directory is **the agent**, and by design.
`dfk raw <cmd>` is advertised in `dfk help` on purpose — the whole point of the
control surface is that it drops to DFHack whenever a verb does not fit — so the
agent can run `dfkit/loadstep` directly, and, holding the screen lock, can walk
DF's own options menu with `dfk top` and `dfk gui pick`, which is precisely the
route `test_switch.py` takes. §11.4's "the agent never switches" is therefore a
rule the agent *keeps*, not a wall it *meets*. Taking `raw` away would not change
that either: `run_lua` is `cd $DF && ./dfhack-run`, `/opt/df/dfhack-run` is
world-executable, and `dfk` already runs *as the agent* — so the agent executes
that binary directly whether or not a verb offers it, and DFHack's RPC port is
plain localhost TCP underneath. The floor is the RPC port, not `raw`. Which is
the stronger form of the same conclusion: a gate here is a consistency
guarantee, and calling it a security boundary would be describing a fence with
no fence.

So the pin's job is smaller and more useful than "stop the switch". It gives the
turn **one** `TURNS`/`SESSIONS`/`state` path for its whole life, and it gives the
refusal a name to print. A turn that switches under itself then fails at the next
verb, naming both fortresses, instead of silently splitting its record across
two directories. That is a consistency guarantee, not a security boundary, and
it should not be described as one.

The mismatch branch itself is now measured, and it had never been run before:
every test either loads the bound fortress or loads none, so `check_site()`'s
comparison always came out equal, and a branch that always passes is a branch
nobody has checked. `test_switch.py` forges `harness/site` with a foreign
`(id1,id2,site)` against the loaded fortress and watches both predicates refuse,
naming both fortresses:

    PASS  a bound fortress that is not the loaded one is refused
    PASS  a gui press refuses the WRONG fortress even though it allows none
    PASS  putting the binding back restores SITE-OK

**The pin is measured against a real switch, and that is a different kind of
evidence.** `test_switch.py` now writes one the way the server does, *before*
leaving the fortress, so the four refusals among 11.6's seven step-5 checks are
against a fortress that has genuinely gone. It is the only check on this gate
that does not rest on a file this repo forged.

Be precise about what the FORGE is worth: it measures the **comparison**, not a
genuinely different fortress. Every switch measured so far returns to the *same*
fortress, because leaving forks the save folder within one timeline and
`sitecheck` still says `SITE-OK` across it (§11.3). Nothing has yet loaded a
second save into a bound container and watched the binding refuse; that needs a
second fixture, and stays marked unmeasured until it has one.

So the active fortress is sampled **once**, at `turn_started()`, and pinned for
the turn's lifetime; the resolvers honour the pin; and `check_site()` compares
the loaded game against *the pin* rather than against whatever is on disk. A
switch mid-turn then fails the way it does today — loudly, at the next verb,
naming both fortresses — instead of silently splitting a turn's work across two.

**The pin cannot be an environment variable, and this is the detail to get right
first.** `util.lua`'s `fortpath()` runs *inside the DF process*, so its
`os.getenv` reads DF's environment, not the turn's — the same fact LIFECYCLE.md
records about `DFK_FORTS` at /opt. Handing the turn a variable therefore moves
the bash resolver and leaves the Lua one pointing somewhere else, which is worse
than either being wrong consistently. So the pin is a **file**: `server.py`
writes `harness/.pin` at `turn_started()` from the identity it observed, removes
it at `turn_finished()`, and both resolvers plus `check_site()` read it. Three
consequences worth writing down before anyone starts:

- `dfhack.probe()` must return `id1/id2/site/name`, not today's `fort` boolean.
  The server cannot write a pin it has no way to observe, and §11.2's third
  problem — the UI cannot name the fortress — is closed by the same change.
  **Done (step 2.)** `probe()` carries an `identity` object, or `null` when DF
  is between fortresses; `Game.identify()` caches it for five seconds and only
  ever asks a game that is `playing`, so polling `/api/status` cannot wake a
  parked container; and the header names the fortress. The three states are kept
  apart deliberately — a name, "no fortress loaded", and "could not ask" are
  different facts, and the tier-1 check that matters is the one proving a failed
  probe *clears* the name rather than letting the last fortress's name fly over a
  game that is no longer it. One coupling was accepted knowingly: `probe()` now
  `reqscript`s `util.lua`, so the save loop, `park()` and `wait_ready()` depend
  on the verb library where before they depended on nothing but `df.global`. It
  is left **fatal** rather than falling back to a nameless probe — the marker
  never prints and `probe()` raises — because a save loop that quietly stops
  knowing which fortress it is saving is the failure this section is about.
- The bash side still wants `DFK_HARNESS` for tests, and it crosses
  `sudo -u agent` in `play`. (`PLAY_FORT` used to cross with it; the pin
  replaced it, so the `env_keep` list is one name shorter.) That means the
  sudoers `env_keep` in the Dockerfile, not `--preserve-env` — for the reason already recorded in `play`: preserving on
  the command line needs the `SETENV` tag, which would let the caller put *any*
  variable into the agent's environment.
- With no pin present — a verb run by hand, a test, a player-driven session with
  no turn in flight — the resolver falls back to the loaded game's own identity.
  That is the correct answer outside a turn and the dangerous one inside it,
  which is the whole reason the pin exists.

### 11.6 What has to change

1. **Three resolvers, one decision.** `fortpath()` in `dfkit/dfk`, `fortpath()`
   in `util.lua`, and `HARNESS` in `dfkit/play`. They already agree via
   `DFK_HARNESS`; they must go on agreeing via the pin.
2. **`server.py`.** `HARNESS`/`TURNS` become functions of the active fortress.
   `sweep_turns()` at boot must sweep *every* fortress's directory, not one —
   a container that died under a turn on A and comes back to B leaves A's record
   saying "running" for ever. `status()` carries identity. `start_turn()` gains
   the §11.2 gate, and refuses **two** conditions rather than one: the loaded
   fortress is not the bound one (name both), and *no fortress is loaded at all*
   — DF sitting on the title screen. §8 already settled that no session may begin
   before a fortress is loaded; the check is not in `turn_started()` today, which
   checks the phase and the turn count and nothing else.
3. **The sessions tab and the carry-forward.** `list_turns`, `turn_log` and
   `play`'s `CARRY` block all read `TURNS`; all three follow the pin, or a turn
   on B is briefed on A's last three turns.
4. **Pruning becomes per-fortress.** `KEEP_TURNS = 20` and `play`'s
   last-20-sessions sweep are global today. Left global, a busy fortress
   evicts a quiet one's history.
5. **Migration, and it is easier than it looks.** The deployed fortress has a
   flat `harness/{site,state,turns,sessions}`. The key does not need a loaded
   game to derive: `harness/site` already holds `id1/id2/site/name`, written by
   `check_site()` the first time it saw the fortress. So the move happens at
   restore, from that file, with no loaded game and no half-migrated state in a
   running server. `LAYOUT` is not bumped, for §2.2's reason: nothing moved from
   DF's point of view; a path was added under ours. One case to *report* rather
   than guess at — `harness/state/` present with no `harness/site` beside it,
   which is only reachable by running an ungated writer directly. Do not invent
   a key for it; say it is there and unattributable.
6. **`dfk help` is lying today, and the fix is an instrument.** It advertises
   `fort`, `forts`, `newfort`, `save`, `saves`, `embark`, `load`, `doctor`,
   `chronicle`, `said`, `playbook`, `wiki` and `test`; the `case` dispatches none
   of them and falls through to `unknown verb`. AGENT.md tells the agent "Full
   list `dfk help`", so this is the harness lying to the model about its own
   surface, once per turn, and the list above should not be trusted either — it
   was read by eye. Extract every `dfk <verb>` from the heredoc, diff it against
   the `case` labels, and make *that* a tier-0 check; then the list is generated
   and stays true as the surface changes. Step 0, whatever else is decided here.

**Done (step 4.)** -- 3., 4. and 5. are closed; 1. and 2. are half closed, and
the halves are worth naming. 1. and 2. each describe two things: per-fortress
resolution and the *pin* that keeps three resolvers agreeing mid-turn; a
`start_turn()` that refuses *no fortress* and one that refuses the *wrong*
fortress. Step 4 lands the first of each. The pin and the wrong-fortress refusal
are step 5, and they are the reason this step is not deployable on its own. The
no-fortress refusal arrived here rather than in step 5 because `run_turn()` files
its record under a key and hands `play` the same one: with no fortress there is
no key, and there is nowhere for the turn to go.

`harness/` is
`harness/forts/<key>/{site,state,turns,sessions,scratch}`, keyed
`id1-id2-site`. The key is plain and greppable on purpose: a shell script has to
derive it from a `site` file with no game running, and a structured one would
have needed a parser in `dfk`, in `play` and in `saves.py` before anything could
be migrated.

**The key travels back on the line that grants permission.** `dfkit/sitecheck`
already made the round trip that says whether this fortress may be acted on; it
now prints `SITE-OK <key>`, and `require_site` reads both out of the same
answer. Asking twice -- once for permission, once for the name -- is two answers
that can disagree, and the window between them is exactly the one §11.5 is
about.

**Both resolvers die rather than fall back.** `fortpath()` in `dfk` and in
`util.lua` refuse to resolve when no fortress is bound, with a message that says
this is a missing gate and not a missing file. A fallback to the shared root is
how the flat layout would quietly come back, one verb at a time, and it would
work perfectly until two fortresses shared an anchor.

**The turn claims the fortress before it asks which one it is,** and that order
is load-bearing. `identify()` answers `None` for any phase but `playing`, and
the last thing a turn does is save -- so identifying first would answer a
request arriving in that window with "no fortress is loaded, open one from the
title screen" about a fortress that is loaded, during a turn that is plainly
running. That is the same misdirection `turn_started()` orders its own two
checks to avoid. Inside the claim the phase is guaranteed `playing`, so a `None`
there means genuinely no fortress, or DFHack could not be asked -- two different
sentences, both true when they are said.

**Migration is ordered, not flagged.** The directories move first and `site`
moves last, so a flat `site` still present means "unfinished" and re-running
completes it; idempotence is a property of the order rather than of a marker
somebody has to remember to write. The merge branch deletes the flat copy of
anything the new place already has -- the new place is the newer of the two,
because anything written since the last attempt was written there. Leaving it
was not harmless: `site` moves regardless, the migration reports itself
finished, and every boot afterwards finds a flat `state/` with no `site` beside
it and raises 5.'s unattributable alarm about a directory this code left there.

**What moved between tiers, and why that is not a weakening.** Tier 2's first
check runs with no fixture on purpose -- it is the one that must still work
after a DF version bump -- so its container has no fortress, and a turn now
needs one. The end-to-end HTTP round trip (202 -> record -> log) moved to tier
1, where `make_app(startup=False)` mounts the real route table without raising
DF and a stubbed identity supplies a key. Nothing was lost: that check ran at
the title screen with `PLAY_BIN=/bin/echo`, so it never had a fortress either.
What tier 2 asserts now is the refusal, and that the refusal says *no fortress*
rather than blaming the bridge. The path-traversal check moved with it for a
different reason: at the title screen every session id 404s, well-formed or not,
so it was passing without ever reaching the guard it exists to test. It now runs
with a fortress, behind a well-formed id that 404s honestly.

**`test_switch`'s forge means something different now.** It writes a mismatched
`site` into `forts/<key>/site` -- the fortress's own file, not a shared one --
so what it measures is still the comparison and not a second fortress. The
standing gap is unchanged: no test has loaded a genuinely different
`(id1,id2,site)` into a bound container and watched the binding refuse.

**The unattributable alarm fired on its first real run, and was right.**
`test_fortress` writes its scratch scripts into `harness/scratch/`, left an empty
one behind, and the restore later in the same test reported a flat directory it
could not attribute -- 5.'s case, raised by the test that exists to check for
it. The scratch moved under the fortress's own directory, where a turn's scratch
already goes. Worth saying because the alarm cost nothing and found something
the same day it was written.

**Both new fixes were put to a negative control**, because a check that has
never failed is a check nobody has read. Reverting `start_turn` to
identify-then-claim makes the save-window test fail with exactly the sentence
the ordering exists to prevent -- `'No fortress is loaded. Open one from the
title screen first...' != 'A turn is already running.'`. Restoring the
skip-if-exists merge and the suppressed `rmdir` makes the migration test fail on
`the merged-from directory was left behind`. Neither test passes because the bug
is absent from the file; both pass because the fix is present.

**This step opens the §11.5 window rather than closing it.** Per-fortress
directories mean a mid-turn switch now silently resolves into *another
fortress's* directory, where before it resolved into the one shared one. Step 5
-- the pin -- closes it. Land them together; `main` between the two is not a
deployable SHA.

**Done (step 5.) -- the pin.** With this, 1. and 2. are closed and so is every
item in this list: 6. was step 0, 3./4./5. landed with step 4, and the two
halves named above are both here.

**Step 4 turned the wrong-fortress gate into a checksum, and the pin is what
gives it something real to compare against.** `check_site()` compares the
binding in `site` against the loaded game -- but that file now lives in a
directory *keyed by* the loaded game's identity, so bound and live agree by
construction and the mismatch branch is reachable in production only by a
corrupted file. The pin is a name that does not move when the player moves.

**Where it lives and what it says.** `harness/.pin`, at the shared root and not
under a fortress: one DF process holds at most one active fortress, so at most
one turn can be running against one -- and the file has to be findable by a
caller with *no* fortress loaded, which is exactly the case it exists to answer.
`key=`, `session=`, `started=`, in the same flat `k=v` as `site`.

**The server writes it after the claim.** It cannot go inside `turn_started()`:
step 4 moved `identify()` below the claim, so the key is not known there.
`turn_finished()` removes it under the same lock that releases the claim, so the
pin's lifetime on disk is the claim's lifetime in the process. The gap between
the claim and the write is harmless by construction -- nothing reads the pin
until the turn spawns, which is the next statement.

**And it is cleared at boot unconditionally, which is not a crash-only fix.**
`save_after_turn()` runs while the turn is still held, so *every healthy
post-turn snapshot contains a pin*. A restore brings it back, and nothing else
would ever remove it: the container would start life believing a turn owned a
fortress and refuse every gated verb for the rest of its life. It is cleared
beside `sweep_turns()`, in the same boot path, for the same reason.

**Both callers ask the pin first.** `check_site()` consults it ahead of
`fortpath()`, which `qerror`s on the same disagreement and would kill the script
before the sentence could be printed -- and ahead of the map check, because with
a turn pinned "no fortress is loaded" is true of the game and useless about the
turn: it sends whoever reads it looking for a crash instead of for the switch. A
*nil* live identity is a mismatch here, not an exemption. `fortpath()` keeps its
own check as a defensive `qerror` that resolves neither fortress; reaching it
means a writer got past the gate.

**The title-screen exemption now has a condition.** `require_site_or_none` lets
a press through with no fortress loaded, because there is no map to change and
no path to resolve (11.5). With a turn pinned that stops being true: the
controls *on that screen load fortresses*, so a press there is the switch
itself, performed by the harness -- §11.4's one prohibition. With no pin the
exemption stands exactly as described.

**`PLAY_FORT` is gone.** It was a second copy of a fact the server writes to the
pin in the same breath, and two copies of one fact can disagree while one
cannot. Removed from `play`, from `run_turn()`'s environment and from the
sudoers `env_keep`. `play` reads the pin, and asks the game only when there is
no pin at all -- which means no turn was claimed and a person is running the
script by hand.

**Item 2's wrong-fortress refusal closes by the pin rather than by a check in
`start_turn()`.** The pin is *created* there, so there is no wrong fortress to
refuse yet, and a pre-existing pin would mean a running turn -- which the claim
already refuses as "a turn is already running". The refusal belongs where the
writing happens: at verb time, inside the turn.

**The discriminating measurement, and it needed no second fixture.** Every
earlier check on this gate forged a file and so measured the comparison.
`test_switch` now writes a pin the way the server writes one, *before* the
switch, and then does the real thing: the player's own Escape, the real cursor
on DF's own "Save and return to title menu", the same process throughout. At the
title screen the fortress the turn was pinned to really has gone, and nothing
about that state is forged:

    PASS  a verb still acts on the fortress the turn is pinned to
    PASS  and a press into the pinned fortress is still allowed
    PASS  the gate refuses when the fortress a turn was pinned to has left
    PASS  the refusal names the turn and the fortress it began on
    PASS  a gated verb inside the turn stops rather than resolving a path
    PASS  a press at the title screen is refused while a turn is pinned
    PASS  and with the pin gone the title-screen exemption is back

What the harness says when it refuses is the whole of what the pin buys, so it
is worth quoting once in full:

    DFKIT-ERROR: the fortress this turn belongs to is not the one loaded.
    Turn 20260101T000000Z-switchtest began on fortress 656510743-1242756465-247;
    the game now has no fortress loaded at all. A turn cannot follow the player
    across a switch: acting now would read one fortress and write this turn into
    the other's files. Nothing was done. The turn ends here; the fortress the
    player chose is unharmed.

That is the first check on this gate that measures a genuine state change rather
than a file this repo wrote. **The standing gap is unchanged**: no test has
loaded a genuinely different `(id1,id2,site)` into a bound container, and that
still needs a second fixture.

**`doctor` looks for a pin that outlived its turn**, against the server's own
turn count. Same shape as the screen lock it already checks: state whose only
remover is the thing that died, invisible from everywhere else, and the whole
harness refusing a fortress nothing is wrong with.

**Negative controls.** All three fired. Dropping `write_pin()` from `start_turn` fails the tier-1
round trip on `'key=1-2-3' not found in 'cat: .../.pin: No such file or
directory'` -- the turn script's own view of the pin, taken while the turn ran.
Dropping the boot clear fails on `a restored pin outlived the container that
wrote it`. And making `check_site()` stop reading the pin fails four of the
seven checks above with exactly the answers the pin exists to replace:

    FAIL  the gate refuses when the fortress a turn was pinned to has left
          -- ['SITE-NOFORT']
    FAIL  a gated verb inside the turn stops rather than resolving a path
          -- ['DFKIT-ERROR: no fortress is loaded']
    FAIL  a press at the title screen is refused while a turn is pinned
          -- ['hovering cell 1,1 (pixel 12,18)']

(The fourth failure is the wording check on the first of those, which sees
`SITE-NOFORT` where the turn's name and fortress should be.) That last line
above is the one to keep: without the pin the harness reaches into DF's
own title screen, mid-turn, and moves the cursor over a control that loads
fortresses.

Known red, deliberately: tier 3's `SMOKE_TURN=1` block drives a turn through the
UI against a container with no fortress, and now waits for a turn row that will
never appear. Giving that container a restored fixture changes what tier 3
costs, which is a decision and not a fix.

### 11.7 What does not change, and why say so

The Worker, the single DO named `private-fortress`, `max_instances: 1`, R2
keying by `ctx.containerId`, the snapshot format and `LAYOUT`, `regroup_harness()`
(already recursive), the screen lock, the pause protocol, and the one-turn-at-a-
time rule. One DF process means one active fortress means the turn lock is
already the right shape: there is no such thing as two concurrent turns on two
fortresses, and nothing here should invent one.

Park is also untouched. That was conditional when this was written — on whether
switching costs a restart — and §11.3 settled it: the whole round trip happens
in one DF process, so there is no deliberate kill for `watch()` to mistake for a
crash and no `switching` phase to invent. The park path does not change at all.

### 11.8 Costs, and the questions worth deciding early

- **The snapshot is monolithic and re-uploads everything on every park.** The
  test fixture is 12 MB compressed for a small fortress; a real one is larger,
  and N fortresses multiply it, on every park and every post-turn save. §11.3
  adds one folder per fortress to that count — the first time each is left, DF
  writes it to a new folder and the old one stays on disk — after which it stops
  growing. Nothing
  breaks — R2 chunks at 16 MiB — but the bill and the park latency both scale
  with fortresses the player is not playing. Per-fortress snapshot keys with a
  manifest-of-manifests is the fix if it matters; measure before building it.
- **§2.2's unbounded `jobfeed.txt` multiplies.** 870 KB on the live `/opt`
  fortress today, append-only, with consumers holding byte offsets into it, and
  now one per fortress in a backup path.
- **Naming and renaming.** §11.4 recommends a derived key; a player-visible
  label on top of it is unresolved.
- ~~**What retirement means here.**~~ **Settled, step 6 — see below.**

### 11.9 Retirement (step 6)

`/opt` made retirement a harness state (C6), never a DF action, and that is what
ported. DF's own menu offers "Retire the fortress" and "Abandon the fortress to
ruin", which are real and irreversible and belong to the player at the keyboard;
`dfk fort --retire` presses neither. It writes `forts/<key>/retired` — flat `k=v`
like `site` and `.pin` — and touches nothing else. The save still loads, the
binding still holds, and every verb still answers: a retired fortress is one
whose *story* is over, not one that has been taken away.

**Kept, never deleted.** The marker is a flag; the records are what C6 protects.
`--unretire` removes the marker and is the only delete in the section, because
"I retired the wrong one" needs a way back that is not hand-editing the harness.
That the rest of the harness deletes nothing was checked rather than assumed,
and the grep is worth stating exactly, because the first one I ran
(`rmtree|rm -rf|rmdir|unlink|shutil`) missed `play`'s `xargs rm -f` and would
have missed `--unretire`'s own `rm -f`. What ran was
`\brm\b|unlink|rmtree|rmdir|os\.remove|filesystem\.(rm|unlink)` over
`*.py`, `dfkit/dfk`, `dfkit/play`, `pi-ext/` and the DFHack Lua scripts. Outside
the tests it finds seven sites, and every one is bounded: the two per-fortress
prunings (`play`:115–116, last-20 scratch and sessions; `prune_turns`, last-20
turn records and their logs), `clear_pin()`, `saves.py`'s migration dropping a
*stale flat copy* of a file that already exists in the new place, `play`'s
scratch stderr file, and `--unretire`. The Lua side deletes nothing at all. No
test asserts this — a check on a property that holds by nothing being there is a
check that cannot fail — so the grep is the record.

**Which fortress, and the one way it could lie.** With no key, the existing
resolver: `require_site`, which already refuses no-fortress and a pinned turn
whose fortress has left. With a key, the fortress is identified by its own
`site` file, so **no fortress need be loaded** — that is most of what the verb is
for, since a dormant fortress is reachable no other way, and it is why `fort`
and `forts` join step 3's written exemption list. Not asked at all would be a
different and false claim: the game is still asked, by the gate. Joining that
list means "not gated by `require_site`", not "ungated", and the first draft
here got that wrong — with an explicit key the verb went straight to the files,
which meant that in a turn pinned to a fortress the player had walked away from,
where every other verb refuses, `fort --retire <key>` would still act. So the
explicit-key path, `--unretire` and `forts` all take
`require_site_or_none`: allowed with no fortress, allowed with another
fortress, refused when the pin says this turn's fortress has gone. *The turn
ends here* has to mean every verb, or it means nothing. **Live figures — game date,
final population, dwarves dead — are recorded only when the key is the loaded
game's.** Filing the running fortress's last day under a dormant one would be a
fabricated record, and a record is the entire point of the file. The tier-2
check compares `final_population` against `dfk status`'s own number rather than
against a shape, and forges a second `forts/9-9-9/site` to watch the guard
withhold them — forging is right here for §11.5's reason: what is measured is
the guard, not an identity.

**The key is optional and the note is a flag**, unlike `/opt`'s second
positional. Keys here are derived digits, so `fort --retire "we starved"` would
have been read as a key and refused with a message about the wrong problem.

**`status()` gains `retired`, with three states**, the same discipline as the
identity in step 2: `null` when there is no fortress to ask about, `false` when
one is loaded and running, the marker's fields when it is over. Collapsing the
first two would have the UI say "active" about a container sitting on the title
screen. `dfk forts` is the shell half — one line per `forts/*/site`, key, state
and DF's own name for the fortress, none of which needs a game loaded — and it
is how a caller with nothing loaded finds a key to pass. It does ask the game
one question, through the gate: which fortress is loaded now, so it can mark
that line with a `*`. With none loaded, no line is marked and every line is
still there. Note the precise shape of what these two verbs do not need: a
*fortress*, not a *game*. Both go through the gate, so both need DFHack to be
answering — in a parked container, or one where DF is not up, they refuse like
every other verb. That is the cost of gating them, it is deliberate, and the
alternative was the hole in the paragraph above.

**The discriminating test is about a neighbour.** The pin and the marker are
both harness files under the same root, both written by us rather than by DF,
and step 5 taught the boot path to clear the pin unconditionally. The obvious
next change — "clear the stale harness state at boot" — takes the marker with
it. So tier 1 drives the real `restore_game()` with both present and requires
the pin gone and the marker still there: a claim expires with a process, a
record does not. Tier 2 takes the same marker through the R2 round trip, because
"it is under a directory that is in `SAVE_DIRS`" and "it came back" are
different claims and only one of them is evidence.

**A flake found on the way in, and it was not this step's.** Adding a class to
`test_turns.py` turned up an intermittent failure in `TurnEndpoints`: about one
run in ten, `/api/turns/<session>/log` answered "No fortress is loaded" and the
run finished five seconds early — 4 runs in 20, measured. `PARK_GRACE` is
0.05s for that whole file
because `ParkLifecycle` needs it short, so `turn_finished()` starts a countdown
that lands mid-assertion; the park moves the phase off `playing`, `identify()`
answers `None` for any other phase, and the endpoint tells the truth about a
container that has just been put away. Measured rather than assumed: the
**committed** `HEAD` version failed 1 run in 10 and the step-6 version 3 in 10,
so the race was already there and the new class only changed its odds.

**And the control arm was not running the fix.** Pinning `PARK_GRACE` to 600
inside the class looked right, ran green 14 times in a row, and went in. The
controlled 10-run loop then scored the *fixed* version **8 ok, 2 failed** —
statistically indistinguishable from the 7-and-3 it was meant to repair — and
that was written down here as "the first fix was not one". It was wrong, and the
thing that caught it was a line number.

All three arms failed at `test_turns.py:498`. The fix inserts lines above that
assertion, so a file carrying it cannot report 498 — as measured, that file's
assertion sat at 506. Whatever the "fixed" arm ran, it was not the fixed file;
the timestamps say it ran the image's baked copy, which was rebuilt mid-loop. Its runs 1–5 are stamped 21:24 and its runs 6–10 are stamped
21:51, either side of a 21:45 rebuild — one clean failure and one wedge in the
five that ran the old file, five green in the five that ran the new one. The fix
was in the source and never in the container until halfway through its own
control arm.

Measured again, with the mount checked directly rather than inferred
(`docker run … grep -c "PARK_GRACE', 600" /app/test_turns.py` prints 1 for the
image and 0 for the mounted no-fix file): **with the line, 20 ok and 0 failed**;
**without it, 16 ok and 4 failed**. Of those four, the two that printed a
traceback before the wedge below ate the rest both report line 505, which is
where that file's own assertion is — distinct line numbers being the check that
each arm ran what it claimed to. The 20-run arm carried the tracer as well as
the fix, so it is a measurement of the line's effect and not of the shipping
file byte for byte; the no-fix arm is the shipping file with one line removed. `PARK_GRACE` is therefore causal, the class-level pin does
repair it, and the mechanism in the comment stands.

Two lessons, and only one of them is the one I first wrote down. Fourteen greens
in a row is what a one-in-five failure looks like about 4% of the time, so a
passing run is still not evidence a fix worked — that much holds. But the tally
that overturned it was itself a lying instrument, and a harsher one: a control
arm that silently measures the unmodified code will *confirm* any conclusion you
already fear. The cheap defence is the one that worked here — make the two arms
differ somewhere visible that has nothing to do with the outcome, and check that
the difference shows up in the result.

**A second defect, recorded and not chased.** A failing run in `test_turns.py`
sometimes wedges: the last line is `Close running child process: kill
<_UnixSubprocessTransport closed pid=12 running>` and the process never exits.
It happens only on the failure path, it has blocked a tier 1 run until the
container was killed by hand, and in the runs above it swallowed two of the four
no-fix failures' tracebacks and blocked both loops until the containers were killed by hand —
`timeout` without `-k` sends `SIGTERM` to a `docker run` that is itself waiting
on the container, so nothing dies. Open. It is not this step's, and the thing to
notice is that a wedge on the failure path costs the *diagnosis* rather than the
run: the evidence you most need is the evidence it eats.

**What was NOT built, deliberately.** Detecting a retirement or an abandonment
performed through DF's own menus. Once the player presses it the game leaves
fortress mode and lands on the title screen, where `site_identity()` is `nil` —
so harness-retired, DF-retired and quit-to-title are one indistinguishable
state from here. §11.7 asks only that the *records survive* it, and they do, by
nothing ever deleting them. A verb that claimed to notice would be the lying
instrument this document is about. Turns are not refused on a retired fortress
either: `/opt` does not refuse them, the approved line does not ask for it, and
"stays bound so its save can still be loaded to look around" is the stated
intent.

**The negative controls, and what each one printed.** Four, one per claim that
this step is made of, each a real edit run against the real suite:

- **`read_retirement()` returns `False` unconditionally** — the harness never
  looks at the marker. `test_the_marker_is_read_back_field_by_field` fails with
  `AssertionError: False != {'retired': '2026-09-10T00:00:00Z', ...}`, and
  `test_with_no_fortress_there_is_nothing_to_answer_about` with `False is not
  None` — the three-state discipline caught in the same edit, since a constant
  answer collapses "running" and "nothing to ask about" together. Notably the
  *survival* test does not fail here, and that is right: it asserts about the
  file on disk, which is the thing C6 protects, not about the reader.
- **`restore_game()` clears the marker beside the pin** — the plausible-looking
  "tidy up stale harness state at boot" change.
  `test_the_marker_survives_the_boot_that_clears_the_pin` fails with
  `the boot deleted a record, which is the one thing it must not do`. Both
  markers and pins are `k=v` files we wrote under the same root; only the test
  distinguishes them.
- **the live-key equality dropped from `--retire`** — the fiction guard gone, so
  the figures are written for whatever key is named. `test_fortress.py` fails
  with `and it is NOT given the running game's final numbers -- game_date=2nd
  Slate, spring, year 53 | final_population=2 dwarves | dwarves_dead=14`: a
  fortress `9-9-9` that has never existed in this container, handed the date and
  the headcount of the one that is actually loaded. That is the fabrication the
  guard exists to prevent, and it is written into a record meant to outlive the
  game.
- **`require_site_or_none` dropped from `--retire`'s explicit-key path** — the
  hole this step found, put back. `test_switch.py` fails with `retiring by key is
  refused too while the pinned fortress has gone -- ['its records are kept;
  nothing was deleted.']`: the ungated draft did not refuse, it *retired*. The
  companion check passes in the same run, and that is what makes the control
  legible — the refusal being measured is the pin's, not a missing fortress's,
  and the `site` file was on disk at the moment it ran.

**A check that fired on its own, and was right to.** Tier 2's verb sweep reads
the dispatch arms out of `dfk` and requires every one of them to refuse with no
fortress loaded, against a hardcoded `ALLOWED` set — deliberately in the other
direction, so that widening the gate's exemption list without saying so here
goes red. Step 6 widened it, and it went red: `forts -> rc=0: ['no fortress has
any harness state in this container yet']`. That is the answer the verb is for,
so `forts` joined `ALLOWED` and gained a positive check beside `help` and
`screen`; `fort` did not join, because "this one" has nothing to answer with no
fortress loaded, and it refuses in the sweep like everything else. The exemption is now
written down three times — the gate's `case` in `dfk`, the comment above it that
says for each verb *why*, and this set — and a step that changes one and not the
others is stopped here.

## 12. The turn was invisible while it ran

The report was a comparison: on `/opt`'s own web view the transcript page shows
the play-by-play of a session — every command the agent ran and what came back —
and Sky Fortress's equivalent pane said `(nothing yet)`.

It was not a bug in the pane. It was two separate facts that happened to produce
the same blank rectangle.

**The log cannot fill until the turn is over.** `play` runs the agent as
`out=$(pi -p …)`. That is a command substitution, so pi's stdout goes into a
shell variable and reaches the parent — and therefore `run_turn`'s pump, and
therefore `<session>.log` — only when pi exits. For the whole length of a turn
the log file is genuinely, correctly empty, and what lands in it at the end is
the agent's closing report, never its steps.

That capture is not an accident and is not being changed. It is what makes the
empty-reply check work: `play` has to be able to see that a model burned its
budget and said nothing, because a silent no-op reported as a success is the
exact failure this repo is organised around. Streaming pi's stdout straight
through would cost that.

**The play-by-play was already on disk and nothing read it.** pi writes the
session as it goes, one JSON line per step, into the directory `play` pins for
it — `forts/<key>/sessions/`, which step 4 created and `saves.py` already ships
to R2. `/opt`'s transcript page reads exactly that file. Sky Fortress had it,
under a per-fortress path, backed up, pruned to twenty — and served it to
nobody.

So: `GET /api/turns/<session>/transcript`, beside the log rather than in place of
it, and a steps pane above the log in the open turn. Three answers, kept apart
for the same reason the identity and the retirement marker are:

* no such turn — 404, like the log;
* a turn whose file has not appeared yet — 200, an empty list **and a reason**;
* a file — its rows.

The middle one is the whole point. It is the first seconds of every turn, and a
404 there renders as "the agent did nothing", which is the sentence this
endpoint exists to stop the page from saying.

**Why it is readable at all.** pi runs as `agent`, under `umask 002`, into a
directory that is setgid `harness`; `server.py` runs as `dwarf`, which is in that
group. Group permission is the entire mechanism. It is worth writing down because
the identical view at `/opt` went blank once for precisely this reason — the
session file existed and the web process could not open it (JOURNAL 45) — and
because nothing else in this repo would notice if the mode drifted.

**The name is a suffix, not the name.** pi 0.85.1 — the version the image pins —
writes `<stamp>_<session-id>.jsonl` (`dist/core/session-manager.js`). Looking for
`<session-id>.jsonl` finds nothing, and finding nothing is indistinguishable from
the agent having done nothing. Read out of pi's own source rather than guessed
from a filename on the source box, because the two agreeing proves only that the
box runs the version it runs.

### 12.1 The finding: a fixture that agreed with the guess

The first reader took a thinking step's text from `part['text']`. The synthetic
test fixture written alongside it said `{'type': 'thinking', 'text': …}`. The
test passed.

pi writes `{'type': 'thinking', 'thinking': …, 'thinkingSignature': …}`. Every
thinking block in every real session — 2325 of them across the source box — was
being dropped, and the pane still looked *right*: the commands were there, the
output was there, and nothing announced the absence. A test whose fixture is
written from the same misreading as the code is not a test of anything; it is the
misreading, twice, agreeing with itself.

What caught it was running the parser over two **real** session files and
counting the kinds: 37 rows out where 53 parts went in. The fixture now carries
the key pi actually writes, and the survey that found it is cheap enough to state
in full — across every session file on the box there are exactly three part
types, `toolCall`, `text` and `thinking`, and `content` is never a bare string.

`/opt`'s own transcript page has the same defect, in the same line, and has had
it for as long as it has existed. Not fixed here; it is a different tree.

### 12.2 What was proved, and what was not

Four negative controls, each a real edit run against the real suite, each firing
on its own assertion and on no other, and each arm identified by the md5 of the
`server.py` actually mounted in the container that ran it — the discipline §11.9
had to learn the hard way:

* the file lookup made to take any `*.jsonl` in the directory → another turn's
  steps are served as this one's (`[{'kind': 'say', 'text': 'someone elses turn'}] != []`);
* the `user` row kept → the carry-forward block leads the pane
  (`['say', 'think', 'cmd', 'out', 'say'] != ['think', 'cmd', 'out', 'say']`);
* a torn line treated as end-of-file instead of skipped → every step after it
  disappears (`['think', 'cmd', 'out'] != ['think', 'cmd', 'out', 'say']`);
* the not-yet-written case answering 404 instead of 200 with a reason
  (`404 != 200`).

The torn line is in the **middle** of the fixture and not only at the end. At the
end, `continue` and `break` are the same statement, and the control could not
have fired.

**Not proved: no browser has rendered this pane.** The steps pane, its fold over
the log, and the smoke check updated to match are reviewed and not exercised.
Tier 3's turn block has been known-red since the per-fortress layout — the UI
container has no fortress in it, so `/api/turns` is empty there and no row can
open — and giving it a restored fixture is a change to what tier 3 costs, which
is a decision and not a fix. The endpoint and the parser are proved against real
session files; the rendering is not.

## 13. The agent beside the game, not behind it

The two panes took turns. On a phone that is the only thing they can do — 360
points of height and DF wanting all of them — but on a desktop it meant
watching a turn and watching the fortress were different screens, and the player spent
the turn switching between them. The turn is now legible (12), which made the
switching the thing in the way.

### 13.1 The panel is the key rail on the other edge

At 900px and wider, with a fine pointer, `tab-agent` stops meaning "the agent
pane is in front of the game" and starts meaning "the agent has a column beside
it": `#agent` gets `left:auto;width:var(--panel)` and `#screen` gets
`right:var(--panel)`. Below that width, or under a finger, not one rule changes.

Narrowing `#screen` is safe and was already proved safe here: noVNC re-scales
its canvas from a `ResizeObserver` on the element handed to `new RFB` — 
`rfb.js:495`, `this._resizeObserver.observe(this._screen)` — which is why the
mobile key rail can take a strip off the left edge and nothing has to be told.
But that rail is a `pointer:coarse` rule, so it has only ever run under a thumb.
This is the first time the page leans on that observer under a mouse, so the
tier-3 check measures it rather than inheriting the rail's word for it.

**The rule that did not bend.** `#screen` is still never hidden with
`display:none`. That was the original reason the panes were stacked rather than
swapped: a `display:none` container has zero dimensions and whether the observer
fires correctly on the way back was never established. Changing the screen's
WIDTH while it is on show is a different operation from taking it to zero, and
only the second one is forbidden.

**The panel costs the game width, and the memo should say how much rather than
call it negligible.** At a 1440-wide window the panel is
`clamp(320px,26vw,460px)` = 374px, and the picture goes from 1440x900 to
1066x666 — it loses exactly the panel's width, because DF is 1280x800 and any
window wider than 1.6:1 is width-bound. That is the whole cost and it is why
**Fortress** still closes the column and why `localStorage` remembers the
choice.

### 13.2 The new hazard is the keyboard

With one pane at a time, `show()` blurring the RFB on the way in and focusing it
on the way out was the entire answer. Side by side, the player moves between the
panes by clicking, and nothing arbitrates who receives a keystroke except DOM
focus. In DF a stray keystroke is not a typo, it is a command: an order typed
into a game that still holds focus gets played.

Two halves, and only one of them is this page's code. Clicking the instruction
box moves focus by the browser's own rules. Clicking back into the game is
noVNC's `focusOnClick`, which defaults true and focuses the canvas on mousedown
(`_focusCanvas`). Neither is obvious from reading this page's source, so both
directions are asserted.

`show()` grew a `focusPane` argument, false on exactly one path: the restore at
load. The game is still connecting there and noVNC focuses the canvas the moment
it arrives, so taking the keyboard first would leave the player's next keystroke
in a textarea they never clicked.

### 13.3 The buttons stop being tabs

A tablist promises that exactly one panel is showing, and with the column open
two are. In the split, `#tabs` becomes a `group`, the buttons lose `role=tab`
and `aria-selected` and carry `aria-pressed` instead; below it they go back.
Re-synced on the media query's own `change` event, because a window dragged
across 900px changes the answer while the page is open.

### 13.4 The old check was retired deliberately, and replaced with more

The tier-3 block asserted that the canvas kept its exact box when the agent
appeared. That is now the wrong thing to want, and a suite that quietly drops an
assertion because the code changed under it is the way a suite starts lying. So
it is stated here: the invariant was retired, and what replaced it is strictly
larger. The panel must take a real column (>=300px); the picture must genuinely
re-scale when it opens (a canvas that ignored the column would be drawn beneath
it); it must keep DF's 1.6 ratio at both widths; it must come back the same size
when the column closes, within the check's 2px; it must be VISIBLE beside the
panel; a click must move the keyboard each way; and the viewer count must
survive all of it.

Three negative controls, each run in a container with the variant asset mounted
over the image's own copy and the md5 of the mounted file printed from inside
that container, because an arm that silently runs the unmodified code will
confirm whatever you already believe (11.9):

* the panel overlaying instead of narrowing — `right:var(--panel)` dropped —
  `the game did not re-scale when the panel opened, so it is drawn under it`,
  with the canvas reported as `1440x900 -> 1440x900 -> 1440x900`;
* the tab rule left in place — `visibility:visible` dropped —
  `the game is not being drawn beside the panel`. Every geometry line in that
  arm is identical to the healthy run (`1066x666 -> 1440x900 -> 1066x666`),
  which is the entire reason that assertion exists: a `visibility:hidden`
  element still has a box, so measurement alone cannot see a page that stopped
  drawing the game;
* `focusOnClick = false` — `clicking the game did not give it the keyboard
  back`, while the other direction still passed, which is what makes the arm
  legible.

### 13.5 What this change is verified by, and what it is not

This is a change **tiers 0, 1 and 2 cannot see a line of**. It is layout and
focus; there is no endpoint, no struct and no verb to test. The
browser is not a supplement to the verification here, it is the whole of it, so
the tier-3 desktop block ran before the change (green, canvas 1440x900) and
after (green, the numbers above), and the phone blocks ran unchanged in both.

`SMOKE_TURN=1` remains known-red for the reason in 12: the UI container has no
fortress, so no turn row can open. That block is where a browser would finally
render the steps pane, and it is still where it does not.


## 14. A stop button, and the two stops that do not work

A turn runs for minutes and until now nothing could end one. The player asked
for a control to stop the agent -- "a classic red square" -- and the button is
the easy half. What it has to do to the process tree is not.

### 14.1 The tree, and why the obvious stop is wrong

A turn is three processes deep, across a privilege boundary:

    sudo (root, real uid dwarf)  ->  play (agent)  ->  pi (agent)

The server is `dwarf` and holds the top one. Two stops suggest themselves and
both are wrong, which was established by probe in the image rather than by
reading:

* **TERM to the pid the server holds.** sudo forwards it, `play` dies -- and
  bash does not forward signals to its children, so **pi survives with ppid 1**.
  Measured: the grandchild was still running after the parent was reaped. The
  server's `wait()` returns, the record is written, the pin is cleared and the
  claim released, and the next turn is admitted against a fortress the first
  agent is still playing. That is precisely the interleaving that
  `turn_started()` and the pin exist to prevent, reached by way of the stop
  button.

  That second sentence has a hidden dependency worth stating, because getting
  it wrong changes the bug: the server only carries on if it sees EOF, and it
  sees EOF because `play` hands pi **neither** of the server's pipes -- stdout
  goes into `out=$(pi ...)` and stderr into a temp file. An orphan holding the
  server's stdout would hang `run_turn` on the pump instead, which is a
  different failure with a different symptom -- a turn stuck on "Stopping" for
  ever, claim held, agent still playing -- and it is the one the first draft of
  the fixture actually produced. See 14.3.
* **killpg from the server.** The right target, the wrong signaller: the group's
  members are owned by `agent`, killpg checks permission per member, and `dwarf`
  gets EPERM. Measured: `kill: Operation not permitted`, nothing died.

So the group is signalled by someone who owns it. `dfkit/stop` takes a process
group id, TERMs it, and KILLs it if it has to, and `dwarf` may run it as `agent`
through one NOPASSWD sudoers rule. The server spawns the turn with
`start_new_session=True`, which is what gives the turn a group of its own -- and
the pgid is then the pid the server already holds, which cannot be recycled
while that child is unreaped. That last sentence is the entire safety argument
for signalling a group by number, and it is why `proc.returncode is None` is
checked before anything is sent.

### 14.2 The finding: a test that agrees with the code because both are one user

`test_turns.py` runs the server and a fake turn as ONE user. The privilege
boundary that makes this whole design necessary **is not present there**, so a
stopper written as a plain `os.killpg` passes every test in that file and then
returns EPERM in the image. It is 12's lesson in a new shape -- there, a fixture
written from the same misreading as the code; here, a fixture that cannot
express the constraint the code exists to satisfy. That is not a prediction:
the plain-`killpg` server was built and run, and it passed all 44 tests it was
put to.

The split that follows:

* the ORPHAN is asserted in `test_turns.py`, where it is free -- bash fails to
  forward signals regardless of who owns what -- by `pgrep` on a marked
  grandchild, because the exit code is identical whether or not the agent
  survived;
* the BOUNDARY is asserted in `test_agent.py`, which runs as root in the image
  and can be both principals, against the real sudoers rule: that `dwarf`
  cannot signal the group, that the shipped stopper can, and that the
  grandchild dies.

Neither file can check the other's half. Saying so is the point.

### 14.3 The fixture has to imitate the pipes too, not just the shape

The orphan test fakes `play` as a parent waiting on a marked grandchild. The
first version let the grandchild inherit its stdio, which is the one detail real
`play` does not do -- and so the negative control did not fail where it was
aimed. It ERRORED, 63.7s, on `run_turn`'s 30-second wait, twice: the orphan held
the server's pipe open, the pump never saw EOF, and the `pgrep` assertion was
never reached at all. Redirect the grandchild to `/dev/null`, matching what
`play` does to pi, and the same arm takes 5.8s and says `the agent is still
running with nothing holding it`.

Both runs are red, so a suite read by its exit code would have called this
settled. (Read that arm's second failure as an artefact of the arm: its stub
stopper cannot exit non-zero, so 14.6's test has no failure path to take. The
arm answers one question and fires twice.) The arm is not there to go red; it is there to name the bug, and an arm
that fires on the wrong one is a negative control that has not been run. The
redirection is part of the fixture and is commented as such.

### 14.4 Zombies are not alive, and `kill -0` cannot tell

The first stopper waited with `kill -0 -$PGID`. Every stop then sat out its full
five-second grace period and reported `did not go on TERM; killed` about a group
it had already stopped. The turn's top process is a child of the server and is
not reaped until the server has drained its output, so for that window every
dead member is still a signalable zombie. The stopper now reads process states
instead, and the fact that it says `stopped` rather than `killed` is asserted --
because both exit 0, so the sentence is the only evidence there is.

### 14.5 Stopped is not failed

The record carries `stopped`, set from INTENT at the moment the player asked,
not inferred from the exit code -- which cannot carry it. sudo re-raises the
signal to itself, and the same process measured from both sides gives `python
saw returncode -15` / `shell saw 143`; a turn that died of a signal for its own
reasons is indistinguishable from either.

The report gets the sentence a turn lost to a container shutdown already gets,
deliberately word for word: *"What it had already done to the fortress is done;
what it had not is not."* Both are a turn cut off part-done, and the only honest
thing to say about either is which part.

There is no confirmation dialog and the save still happens. What the agent did
is in the running game; discarding it would be reloading to undo a turn, which
is the one thing this harness will not do.

### 14.6 Intent is recorded before the signal, and taken back if it failed

`stopping` and `stopped` are set before anything is sent, because the turn can
die between there and the next await and the record is written by whoever
notices first; a stop recorded after the process is gone is a stop nobody can
prove happened. The cost of that order is a second case it gets wrong by
default: a stopper that throws or exits non-zero stopped nothing, the turn very
likely runs on and finishes by itself, and the record would then claim the
player ended a turn the player did not end. Both flags go back. How a turn ended
is one of two things its history can say, so this is not cosmetic.

The arm: reset `stopping` alone, as the first draft did. One test fails, `a turn
nothing managed to stop is recorded as stopped`.

### 14.7 What a browser can and cannot see here

Tier 3 asserts the control is ABSENT when no turn is running -- a stop button
that is always on screen is one that is usually a lie -- and by `isVisible`,
after 13's arm (b) showed that a hidden-but-laid-out element still measures.
The arm is one character of intent -- `hidden = !turn` becomes `hidden = false`
-- and it fires on that line and no other, every geometry, focus and
persistence line in the run identical to healthy. It cannot press the button: `SMOKE_TURN` is known-red in the UI container, which
has no fortress, so nothing in a browser has ever stopped a real turn. The
endpoint, the stopper and the tree are proved; the click is not.
