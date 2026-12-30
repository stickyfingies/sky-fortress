# Sky Fortress

Dwarf Fortress Classic (53.16) + DFHack running in a container, with a browser UI (noVNC) and an AI agent (via the Pi harness) that can play the fortress alongside you.

It's built to deploy on Cloudflare Containers + R2, but if you're only interested in hooking a local LLM up to Dwarf Fortress, you can ignore the Cloudflare stuff and just look at the DFHack/agent glue under `container/`.

---

## Repo map

### The AI + DFHack glue (reusable locally)

If you want to point your own model at a local Dwarf Fortress instance, these are the files that matter:

- **[`container/dfkit/dfk`](container/dfkit/dfk)** — A plain-text CLI wrapper over `dfhack-run`. Gives the agent clean, verifiable verbs (`status`, `look`, `events`, `dwarves`, `dig`, `build`, `run`, `stuck`, `audit`, `cancel`, `doc`, `wiki`, etc.) instead of making it write raw Lua for everything.
- **[`container/dfhack/scripts/dfkit/`](container/dfhack/scripts/dfkit/)** — The DFHack Lua scripts backing `dfk`. Handles reading live game structs, designating digs, checking stuck jobs, safely cancelling jobs without dangling pointers, and advancing game time across re-pauses and year rollovers.
- **[`container/AGENT.md`](container/AGENT.md)** — The agent's system prompt and operating rules (how a turn works, verifying outcomes against live game state, and not cheating with DFHack).
- **[`container/dfkit/play`](container/dfkit/play)** — Runs a single agent turn via Pi against a running DF instance. Uses a fresh session per turn (so long contexts don't rot) and attaches a temporary per-turn scratch directory to DFHack's script path. Defaults to OpenRouter (`PLAY_MODELS`), which can be pointed at a local OpenAI-compatible server via `OPENROUTER_BASE_URL` or Pi's provider config.
- **[`container/pi-ext/harness.ts`](container/pi-ext/harness.ts)** — Small Pi extension that configures the provider base URL and exposes a one-way `report_harness_issue` tool for logging tooling bugs.
- **[`container/wiki/`](container/wiki/)** — 40 cached Dwarf Fortress wiki pages searchable offline via `dfk wiki`.

### The cloud hosting & web UI

- **[`src/index.ts`](src/index.ts)** & **[`wrangler.jsonc`](wrangler.jsonc)** — Cloudflare Worker handling auth, Durable Object routing, R2 save proxying (`saves.internal`), and OpenRouter API key injection.
- **[`Dockerfile`](Dockerfile)** — Builds the container with DF Classic 53.16, DFHack, Xvfb, x11vnc, Python, Node, and Pi.
- **[`container/server.py`](container/server.py)**, **[`container/dfhack.py`](container/dfhack.py)**, **[`container/saves.py`](container/saves.py)** — WebSocket VNC bridge, unattended DFHack quicksave/restore to R2, idle auto-parking, and turn/screen locking.
- **[`container/index.html`](container/index.html)** & **[`container/assets/`](container/assets/)** — Browser client (noVNC + Agent panel, desktop side-by-side layout, and mobile PWA support with an on-screen key rail).

---

## How the agent plays

1. **One turn at a time, fresh context.** Each instruction (`POST /api/turn` or `dfkit/play "<instruction>"`) starts a clean Pi session. Instead of relying on a huge growing chat history, the agent reads the live fortress state directly through DFHack.
2. **Co-play friendly.**
   - **Clock:** When no browser is connected, `dfk run` unpauses DF and advances time automatically. When a human is watching, the player owns the clock—`dfk run` waits for time to pass rather than unpausing out from under you.
   - **Screen lock:** GUI-driving verbs (`dfk gui ...`) temporarily lock browser input via `x11vnc -R viewonly` while clicking through menus so the agent and player don't fight over the cursor.
3. **Privilege separation.** DF runs as `dwarf` and the agent runs as `agent` (sharing only a `harness` group directory). The agent gets a temporary scratch folder for throwaway Lua scripts so it can't clutter or modify the main harness scripts.
4. **No API key inside the container (in production).** The container runs with internet disabled; the Worker proxies OpenRouter requests and injects the real `OPENROUTER_API_KEY` header on the way out.

---

## Cloud architecture

```
Browser (noVNC + Agent UI)
  → Cloudflare Worker (cookie auth, R2 + OpenRouter outbound proxies)
    → Named Container Durable Object (single shared game instance)
      → aiohttp WebSocket bridge → x11vnc → Xvfb → Dwarf Fortress + DFHack
```

- **Saves:** DF writes saves to `/opt/df/userdata` (`XDG_DATA_HOME`). `saves.py` archives DF's save directory, `prefs/`, and `harness/` into 16 MiB SHA-256-checked chunks in R2.
- **Auto-park:** 10 minutes after the last browser tab disconnects (and once any running agent turn finishes), the server runs a verified DFHack `quicksave`, uploads to R2, and stops the container.
- **Diagnostics:** Agent harness reports and DF crash logs are stored in R2 and browsable at `/diagnostics` without waking the game container.

---

## Development & testing

Requires Node.js, Docker, and Wrangler (for deployment).

```sh
npm ci
npm run types
npm run check
```

Tests are split into tiers by what they require:

| Command | Needs | What it tests |
|---|---|---|
| `npm run check` | Docker | TypeScript build, Docker build/boot check, unit tests for saves, turns, DFHack state machine, and `dwarf`/`agent` permissions |
| `npm run check:fortress` | Docker + `FIXTURE=/path/to/save.tar.gz` | Real DF + DFHack instance with a loaded fortress: `dfk` verbs, time passing, quicksave/restore round trip, `doctor` |
| `npm run check:browser` | Chromium / Playwright | Login, noVNC canvas scaling, desktop side-by-side panel, keyboard focus |
| `npm run check:all` | All of the above | Everything |

To run the opt-in live model test (spends OpenRouter credits):

```sh
PLAY_LIVE=1 LIVE_KEY=/path/to/openrouter.key npm run check:browser
```

To run health checks against a running container instance:

```sh
docker exec --user root <container> /app/dfkit/doctor
```

### Deploying to Cloudflare

1. Create the R2 bucket configured in `wrangler.jsonc`.
2. Set the required secrets:

   ```sh
   npx wrangler secret put ACCESS_TOKEN
   npx wrangler secret put OPENROUTER_API_KEY
   ```

3. Deploy:

   ```sh
   npm run deploy
   ```

---

## Notes & limitations

- **No headless embark/worldgen:** DF requires creating or loading a fortress through the UI first (which is also why tier-2 tests take a `FIXTURE` save).
- **DFHack is version-locked to DF:** If you bump Dwarf Fortress in the `Dockerfile`, bump DFHack to match.
- **Single-player / shared session:** All signed-in browser tabs share one running fortress.
- **No audio:** Video and input only.
- **Deploying mid-game:** Redeploying kills the running container and any active turn—hit **Save now** in the UI first.

---

## License & credits

Dwarf Fortress remains the property of Bay 12 Games. The container image downloads the official Classic archive and preserves its included licenses. Cached wiki articles in `container/wiki/` are from [dwarffortresswiki.org](https://dwarffortresswiki.org/) (see `container/wiki/SOURCE.txt`).
