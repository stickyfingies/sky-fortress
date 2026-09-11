import RFB from '/novnc/core/rfb.js';
const $ = id => document.getElementById(id);
// Phases where nothing changes without a click, and where a game can be started.
const IDLE = ['ready','backed-up','parked','restore-failed'];
const STARTABLE = ['ready','backed-up','parked'];
const labels = {restoring:'Waking your fortress…',ready:'Ready','backed-up':'Ready',parked:'Ready',
  playing:'Playing',saving:'Saving…','backing-up':'Backing up…',
  'backup-failed':'Backup needs attention','restore-failed':'Restore failed',crashed:'Game exited unexpectedly'};
const origins = {'clean-exit':'saved on exit',quicksave:'saved while running','crash-recovery':'recovered after a crash'};
let rfb, timer, starting = false, autoStart = true, attempts = 0;
// The agent pane keeps its own clock and its own idea of what is open, so that
// nothing about it can restart the game tab's polling or stop it.
let turnsTimer, openSession = null, latest = null, sending = false, busyLast = false;
let stopping = false;

function overlay(text, resume = null) {
  $('overlay').hidden = false;
  $('overlay-text').textContent = text;
  $('resume').hidden = !resume;
  if (resume) $('resume').textContent = resume;
}
function fail(message) { $('error').textContent = message; $('error').hidden = !message; }
function when(iso) {
  const at = new Date(iso), today = at.toDateString() === new Date().toDateString();
  const time = at.toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
  return today ? time : `${at.toLocaleDateString([], {month:'short', day:'numeric'})} ${time}`;
}

async function update() {
  try {
    const response = await fetch('/api/status');
    if (response.status === 401) { location.href = '/login'; return null; }
    if (!response.ok) throw new Error('Service unavailable. Retrying…');
    const state = await response.json();
    $('phase').textContent = labels[state.phase] || state.phase;
    $('save').disabled = state.phase !== 'playing';
    $('retry').hidden = !['backup-failed','crashed'].includes(state.phase);
    $('retry').textContent = state.phase === 'crashed' ? 'Back up crash state' : 'Retry backup';
    if (state.lastBackup) {
      $('backup').textContent = `Saved ${when(state.lastBackup)}`;
      $('backup').title = `${new Date(state.lastBackup).toLocaleString()} · ${origins[state.lastOrigin] || state.lastOrigin}`;
    } else {
      $('backup').textContent = 'No backup yet';
      $('backup').title = 'Nothing has been saved to R2 for this fortress yet.';
    }
    showFortress(state);
    fail(state.error || '');
    latest = state;
    $('busy').hidden = !state.turns;
    showLock(state.screen);
    showTimeRequest(state.timeRequest, state.screen);
    syncAsk();
    return state;
  } catch(error) { fail(error.message); return null; }
}

// WHICH fortress this is. Nothing here can change it: the player picks a
// fortress through DF's own title screen and the server only reports what it
// found. The three states are kept apart on purpose -- a named fortress, no
// fortress loaded, and "we could not ask" are different facts, and collapsing
// the last two into a blank space is how a broken bridge reads as an empty
// title screen (EXECUTIVE-CORE.md 11.2).
function showFortress(state) {
  const el = $('fortress');
  if (state.phase !== 'playing') { el.hidden = true; return; }
  el.hidden = false;
  if (state.fortress) {
    el.textContent = state.fortress.name;
    el.title = `${state.fortress.name} in ${state.fortress.world}`;
    el.classList.remove('unknown');
  } else if (state.fortressError) {
    el.textContent = 'Fortress unknown';
    el.title = state.fortressError;
    el.classList.add('unknown');
  } else {
    el.textContent = 'No fortress loaded';
    el.title = 'The game is running but no fortress is open — pick one on the title screen.';
    el.classList.remove('unknown');
  }
}

// -- the screen lock --------------------------------------------------------
//
// The server holds it, x11vnc enforces it, and this only reports it. Setting
// rfb.viewOnly here as well is worth doing -- it stops noVNC drawing a cursor
// the player cannot use, and it takes effect the instant the poll lands -- but
// it is a courtesy on top of the real lock, never the lock itself. A tab whose
// JavaScript is stale, paused by the browser, or simply wrong still cannot type
// into the game, because enforcement never left the container.
function showLock(lock) {
  const held = !!(lock && lock.holder);
  if (rfb) rfb.viewOnly = held;
  $('held').hidden = !held;
  if (held) {
    $('held').textContent = `The agent has the screen — ${lock.reason}. `
      + 'The game is paused and your input is off until it is done.';
  }
}

function showTimeRequest(request, lock) {
  const el = $('time-request');
  // A screen lock is the more immediate explanation when both briefly overlap.
  // A normally running clock needs no interruption; the command simply waits.
  el.hidden = !request || request.state === 'running' || !!(lock && lock.holder);
  if (el.hidden) return;
  const elapsed = Math.max(0, request.currentTick - request.startTick) / 1200;
  const progress = `${Math.min(elapsed, request.days).toFixed(1)} of ${request.days}`;
  const stopped = request.state === 'paused'
    ? ' Time is paused—unpause when you’re ready.'
    : request.state === 'stalled'
      ? ' Time is not advancing; a menu may be stopping it.' : '';
  el.textContent = `The agent wants ${request.days} game day(s) to pass. ${progress} elapsed.${stopped}`;
}

async function action(path) {
  try {
    const response = await fetch(path, {method:'POST'});
    if (!response.ok) throw new Error((await response.text()).trim());
    await update();
    return true;
  } catch(error) { fail(error.message); await update(); return false; }
}

// -- a press and its release must not arrive in the same instant -----------
//
// DF reads the mouse button state once a frame. A person holds a mouse button
// for something like a tenth of a second, so nobody ever noticed -- but noVNC
// synthesises a tap as a press and a release back to back with nothing in
// between, and DF never sees the button down at all. Measured against a
// control on the title screen, with the pointer verifiably on the right cell
// every time: a 0ms or 5ms hold activated it 0 times out of 5, 10ms 4 times,
// 15ms and above 5 times out of 5. That is the whole bug. Every tap on a phone
// aimed perfectly and did nothing, while the same pixel under a real mouse
// worked, because a finger cannot hold a button that noVNC is not holding.
//
// So hold the RELEASE back until the press has been on the wire long enough to
// be seen. Everything goes through one queue, so a second tap cannot overtake
// the first tap's pending release and leave the button stuck down.
//
// Wheel buttons are deliberately exempt: noVNC sends those as instant down/up
// pairs as well, they already work, and queueing them would make a two-finger
// scroll crawl. A real mouse is unaffected -- its press and release are
// already further apart than this -- so the only thing that changes is the
// clicks that were being dropped.
const HOLD_MS = 80;   // one frame at 12fps, and imperceptible to a person
const REAL_BUTTONS = 0x7;   // left, middle, right. Not the wheel.
function holdButtons(screen) {
  const send = screen._handleMouseButton.bind(screen);
  let pressedAt = 0, queue = Promise.resolve();
  screen._handleMouseButton = (x, y, down, bmask) => {
    if (!(bmask & REAL_BUTTONS)) return send(x, y, down, bmask);
    queue = queue.then(async () => {
      if (down) { send(x, y, down, bmask); pressedAt = performance.now(); return; }
      const held = performance.now() - pressedAt;
      if (held < HOLD_MS) await new Promise(go => setTimeout(go, HOLD_MS - held));
      send(x, y, down, bmask);
    // A throw here would poison the chain and every later click with it.
    }).catch(error => console.error('mouse button', error));
  };
}

// -- and two taps in a row must not both land on the first one -------------
//
// noVNC snaps a second tap onto the first tap's position when the two are
// within 50 pixels and a second of each other, so that a double-TAP arrives as
// a double-CLICK on one spot. The 50 is measured on the page, which is right
// only while the game is drawn at its own size. On a phone the 1280x800 screen
// is scaled to the width of the handset, so 50 page pixels is about 20 columns
// and 14 rows of the game -- most of a menu. Measured: tap one cell, wait
// 300ms, tap another ten rows away, and DF's cursor is sitting on the FIRST
// one. Tapping down a list quickly put every click on the top item.
//
// The fix keeps noVNC's rule and its number and only measures them in the
// right space: 50 pixels OF THE GAME, so a phone behaves like a screen at 1:1.
// Clearing the timestamp is how the decision is expressed, because that is what
// noVNC's own check reads. This runs in the capture phase on the container, so
// it lands before the canvas's own handler however the event was dispatched.
const SNAP_PX = 50;   // noVNC's threshold, in the game's pixels rather than the page's
function unsnapTaps(screen, root) {
  root.addEventListener('gesturestart', event => {
    const {type, clientX, clientY} = event.detail;
    if (type !== 'onetap' && type !== 'twotap' && type !== 'threetap') return;
    const first = screen._gestureFirstDoubleTapEv;
    const canvas = screen._canvas;
    if (!first || !canvas) return;
    const shown = canvas.getBoundingClientRect().width;
    const scale = shown > 0 ? canvas.width / shown : 1;
    const apart = Math.hypot(first.detail.clientX - clientX,
                             first.detail.clientY - clientY) * scale;
    if (apart > SNAP_PX) screen._gestureLastTapTime = null;
  }, true);
}

// THE KEYS A PHONE CANNOT TYPE.
//
// A soft keyboard has no Escape, no Enter that DF is happy with, and no arrows,
// and DF needs all of them: Escape backs out of every screen, Space pauses, and
// w/a/s/d move. So they are buttons, in the dead space beside the game.
//
// The keysym and the code come from the markup, and the markup's `data-bind`
// names DF's own action -- a tier-3 check reads data/init/interface.txt out of
// the container and fails if a button and the game ever disagree about which
// key does what.
//
// THE PRESS IS HELD, for the same reason a tap is (see holdButtons): a press
// and a release in one instant can fall inside a single frame and be seen as
// nothing at all. Holding also lets X repeat the key, which is how a player
// scrolls the map with one thumb rather than eighty taps.
const NAMED_KEYSYM = {Escape: 0xff1b, Enter: 0xff0d, Space: 0x20};
const heldKeys = new Map();

function releaseKey(button) {
  const held = heldKeys.get(button);
  if (!held) return;
  heldKeys.delete(button);
  const wait = Math.max(0, HOLD_MS - (performance.now() - held.at));
  setTimeout(() => rfb?.sendKey(held.keysym, held.code, false), wait);
}

function wireKeypads() {
  for (const button of document.querySelectorAll('#pad button')) {
    const {key, code} = button.dataset;
    const keysym = key ? key.charCodeAt(0) : NAMED_KEYSYM[code];
    button.addEventListener('pointerdown', event => {
      // Or the browser makes it a click, a scroll, or a magnifier.
      event.preventDefault();
      // Capture means the release arrives here even if the thumb slides off,
      // and a key that is never released is a key that runs away with the map.
      button.setPointerCapture?.(event.pointerId);
      if (heldKeys.has(button)) return;
      heldKeys.set(button, {keysym, code, at: performance.now()});
      // sendKey is a no-op while viewOnly, which is how the agent's screen lock
      // reaches these buttons without them knowing anything about it.
      rfb?.sendKey(keysym, code, true);
    });
    for (const event of ['pointerup', 'pointercancel', 'lostpointercapture'])
      button.addEventListener(event, () => releaseKey(button));
  }
  // A tab switched away, or a connection dropped, must not leave a key down.
  addEventListener('blur', () => [...heldKeys.keys()].forEach(releaseKey));
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) [...heldKeys.keys()].forEach(releaseKey);
  });
}
wireKeypads();

// The page is exactly as tall as the phone can show, and not a pixel more.
//
// `100dvh` is the obvious way to say that and it is wrong in a standalone PWA
// with viewport-fit=cover: Android reports the dynamic viewport as the whole
// screen, system bars included, so the page came out 56px taller than the
// screen -- and then a focus() scrolled the header off the top. innerHeight is
// the layout viewport, which is the number that means "what can be shown".
function fitToScreen() {
  document.documentElement.style.setProperty('--app-height', `${innerHeight}px`);
}
fitToScreen();
for (const event of ['resize', 'orientationchange', 'fullscreenchange'])
  addEventListener(event, fitToScreen);

function connect() {
  if (rfb) rfb.disconnect();
  overlay(attempts ? 'Reconnecting…' : 'Connecting to your fortress…');
  // Hold the instance: a previous connection's disconnect event can arrive
  // after this one exists, and must not clear the newer screen.
  const screen = rfb = new RFB($('screen'), `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/websockify`);
  screen.scaleViewport = true;
  screen.resizeSession = false;
  // A camera pan repaints every pixel, so the cost of a keystroke is the size
  // of one full frame. Quality 9 is near-lossless and ships ~2.3MB per pan;
  // quality 7 ships ~634KB for the same screen, which is the difference between
  // a pan feeling instant and feeling like half a second. Compression 9 costs
  // encoder CPU we now have to spare on standard-3.
  screen.qualityLevel = 7;
  screen.compressionLevel = 9;
  // DF's window is a fixed 1280x800, so scaling to fit leaves bars; match them
  // to the page so the game reads as edge to edge rather than boxed in.
  screen.background = '#060a07';
  holdButtons(screen);
  unsnapTaps(screen, $('screen'));
  screen.addEventListener('connect', () => {
    attempts = 0; $('overlay').hidden = true;
    // WITHOUT preventScroll THIS IS WHAT TOOK THE HEADER AWAY. noVNC's focus()
    // is a bare canvas.focus(), and focusing an element scrolls it into view:
    // on a phone where the page had come out taller than the screen, the
    // browser scrolled until the game's top edge reached the top of the
    // viewport, which put the header -- and the only route to the agent --
    // exactly its own height above the screen. The height is fixed too; this is
    // the second lock on the same door, because focus is not the only thing
    // that can scroll a page and none of them should be able to move this one.
    const canvas = $('screen').querySelector('canvas');
    if (canvas) canvas.focus({preventScroll: true}); else screen.focus();
    // A tab that opens mid-sequence has to arrive already locked out; without
    // this it gets a live cursor until the next poll.
    if (latest) showLock(latest.screen);
  });
  screen.addEventListener('disconnect', () => {
    // Nothing to send a release to any more; drop them so a reconnected
    // session does not start with a key it thinks is already down.
    heldKeys.clear();
    if (rfb !== screen) return;
    rfb = null;
    // Back off rather than hammering a container that may be gone, and hand
    // over to a button once automatic attempts stop being plausible.
    const giveUp = ++attempts > 5;
    overlay(giveUp ? 'Screen disconnected.' : 'Reconnecting…', giveUp ? 'Reconnect' : null);
    clearTimeout(timer);
    timer = setTimeout(tick, giveUp ? 15000 : Math.min(1500 * attempts, 10000));
  });
}

async function start() {
  starting = true;
  autoStart = false;  // one automatic attempt; after a failure require a click
  overlay('Waking your fortress…');
  const ok = await action('/api/start');
  starting = false;
  if (ok) connect();
  else overlay('Could not start the game.', 'Try again');
  return ok;
}

async function tick() {
  const state = await update();
  clearTimeout(timer);
  if (state && !starting && !rfb) {
    // Opening the page should put you in the game, not in front of buttons.
    if (autoStart && STARTABLE.includes(state.phase)) await start();
    else if (state.phase === 'playing' && attempts <= 5) connect();
    else {
      const canPlay = STARTABLE.includes(state.phase);
      overlay(canPlay ? 'Ready when you are.' : labels[state.phase] || state.phase,
              canPlay ? 'Play' : 'Reconnect');
      // Polling counts as container activity, so it stops once nothing can
      // change without a click; a forgotten tab must not pin a container awake.
      if (IDLE.includes(state.phase)) return;
    }
    // CONNECTING USED TO END THE POLL. `return connect()` left no timer behind,
    // so a tab that reached the game stopped asking about it until something
    // disconnected -- which was survivable while the header was the only thing
    // status fed, and is not now that the screen can be taken away mid-session
    // with a banner to explain it. An open screen already holds the container
    // awake through the viewer count, so polling alongside it costs nothing
    // that the socket was not costing anyway.
  }
  // Fifteen seconds is right for a fortress nobody is touching and far too slow
  // for a banner explaining why the screen has stopped responding. While a turn
  // is running -- the only time the lock can be taken -- ask every second. The
  // go-quiet rule still holds: nothing is running, nothing is polled.
  timer = setTimeout(tick, state && (state.turns || state.timeRequest) ? 1000 : 15000);
}

// -- tabs, and the side panel -----------------------------------------------
//
// A tab switch is a CSS class and nothing else. It does not disconnect the
// screen (viewer_joined/left counts sockets, and dropping to zero starts the
// park countdown under a player who is still there).
//
// On a wide screen with a mouse the same class means something slightly
// different: both panes are on show and `tab-agent` is the panel BESIDE the
// game rather than in front of it (style.css, THE SIDE PANEL). Only two things
// follow from that here -- the buttons stop being tabs, because a tablist
// promises that exactly one panel is showing, and the choice is remembered,
// because the panel costs the game a quarter of its width and nobody should
// have to close it again on every visit.
//
// What does NOT change is how the screen is put away. It changes WIDTH now,
// which is the key rail's move and is safe -- noVNC re-scales from the
// ResizeObserver on its own container -- but it is still never hidden with
// `display:none`, which would take it to zero and leave the observer's
// behaviour on the way back an open question. That rule is untouched.
const split = matchMedia('(min-width:900px) and (pointer:fine)');
const PANEL_KEY = 'fortress.panel';
// Storage is a convenience and a convenience must not be able to break the
// page: a browser set to refuse site data throws on the property itself.
function remember(open) {
  try { localStorage.setItem(PANEL_KEY, open ? 'open' : 'closed'); } catch { /* no memory, no harm */ }
}
function remembered() {
  try { return localStorage.getItem(PANEL_KEY); } catch { return null; }
}

// Side by side, these are not tabs. Re-run on every switch and whenever the
// query flips, because a window dragged across 900px changes the answer.
function syncTabRoles() {
  const panel = split.matches;
  $('tabs').setAttribute('role', panel ? 'group' : 'tablist');
  for (const name of ['fortress', 'agent']) {
    const button = $(`tab-${name}`);
    const chosen = document.body.classList.contains(`tab-${name}`);
    if (panel) {
      button.removeAttribute('role');
      button.removeAttribute('aria-selected');
      button.setAttribute('aria-pressed', String(chosen));
    } else {
      button.setAttribute('role', 'tab');
      button.removeAttribute('aria-pressed');
      button.setAttribute('aria-selected', String(chosen));
    }
  }
}
split.addEventListener('change', syncTabRoles);

// `focusPane` is false only on the restore path at load. The game is still
// connecting there and noVNC focuses the canvas the moment it arrives, so
// taking the keyboard first would put the player's next keystroke into a
// textarea they never clicked -- and in DF a stray keystroke is a real command.
function show(tab, focusPane = true) {
  document.body.className = `tab-${tab}`;
  syncTabRoles();
  $('agent').hidden = tab !== 'agent';
  if (split.matches) remember(tab === 'agent');
  if (tab === 'agent') {
    // Keystrokes belong to the instruction box now. Without this noVNC keeps
    // the keyboard and typing an order plays it into the game instead.
    if (rfb) rfb.blur();
    if (focusPane) $('instruction').focus();
    refreshTurns();
  } else {
    clearTimeout(turnsTimer);       // nothing is watching them now
    if (rfb) rfb.focus();
  }
}

// -- the agent pane ---------------------------------------------------------

function syncAsk() {
  const playing = latest && latest.phase === 'playing';
  const busy = latest && latest.turns > 0;
  const turn = latest && latest.turn;
  $('send').disabled = sending || !playing || busy;
  // The stop button exists only while there is something to stop, and it names
  // the turn it will stop: `turn.session` is what the request is aimed at, so a
  // click cannot land on a turn that started after the page last polled.
  $('stop').hidden = !turn;
  $('stop').disabled = stopping || !!(turn && turn.stopping);
  if (sending) return note('Sending…');
  if (turn && turn.stopping) return note('Stopping the turn…');
  if (busy) return note('A turn is running. Stop it, or wait — two at once would undo each other.');
  if (!playing) return note('Start the fortress on the Fortress tab first.');
  note('The agent plays the fortress. It will not narrate what happened.');
}
function note(text) { $('ask-note').textContent = text; }

function stateOf(turn) {
  if (turn.exit === null) return ['running', 'running'];
  // STOPPED IS NOT FAILED, and it is read from the record's own flag rather
  // than from the exit code, which cannot tell them apart: a turn killed by a
  // signal and a turn that died of one for its own reasons land on the same
  // number. The server records what the player asked for where they asked.
  if (turn.stopped) return ['stopped', 'stopped'];
  if (turn.exit === 0) return ['done', 'done'];
  return ['failed', `exit ${turn.exit}`];
}

let rendered = '';
function renderTurns(turns) {
  // Rebuild only when something actually differs. A poll every three seconds
  // that recreates the list would wipe the open log's scroll position and any
  // text the reader had selected in it, every three seconds.
  const key = turns.map(t => `${t.session}:${t.exit}:${t.session === openSession}`).join('|');
  if (key === rendered) return;
  rendered = key;
  const list = $('turns');
  list.textContent = '';
  $('turns-empty').hidden = turns.length > 0;
  for (const turn of turns) {
    const [kind, label] = stateOf(turn);
    const item = document.createElement('li');
    const head = document.createElement('button');
    head.className = 'turn-head';
    head.setAttribute('aria-expanded', String(turn.session === openSession));
    for (const [cls, text] of [['turn-when', when(turn.started)],
                               ['turn-what', turn.instruction],
                               [`turn-state ${kind}`, label]]) {
      const span = document.createElement('span');
      span.className = cls;
      // textContent throughout: an instruction is the player's text and a log
      // is the agent's, and neither is ever this page's markup.
      span.textContent = text;
      head.append(span);
    }
    head.onclick = () => {
      openSession = openSession === turn.session ? null : turn.session;
      stepsRendered = '';    // a different turn's steps are different steps
      refreshTurns();
    };
    item.append(head);
    if (turn.session === openSession) {
      const body = document.createElement('div');
      body.className = 'turn-body';
      const info = document.createElement('p');
      info.className = 'turn-note';
      info.textContent = turn.exit === null ? 'Running…'
        : `${turn.stopped ? 'Stopped' : 'Finished'} ${when(turn.finished)}`
          + ` · save: ${turn.save ?? 'not attempted'}`;
      // THE PANE BELOW IS CUT; this is not. The pane caps every step and keeps
      // the last of them, because it is fetched every three seconds. The export
      // is fetched once, on a click, and is the whole turn as plain text -- the
      // thing to copy out when a turn needs studying somewhere else.
      const full = document.createElement('a');
      full.className = 'turn-export';
      full.href = `/api/turns/${encodeURIComponent(turn.session)}/transcript.txt`;
      full.target = '_blank';
      full.rel = 'noopener';
      full.textContent = 'Full transcript';
      info.append(' · ', full);
      // Two panes, and they are not the same thing. The steps are what the
      // agent did, written by pi as it goes; the log is what the turn script
      // printed, which arrives all at once at the end. The steps go on top and
      // open, because during a turn they are the only pane with anything in it.
      const steps = document.createElement('div');
      steps.className = 'turn-steps';
      steps.id = 'open-steps';
      steps.textContent = 'Loading…';
      const raw = document.createElement('details');
      raw.className = 'turn-raw';
      const summary = document.createElement('summary');
      summary.textContent = 'What the turn printed';
      const log = document.createElement('pre');
      log.className = 'turn-log';
      log.id = 'open-log';
      log.textContent = 'Loading…';
      raw.append(summary, log);
      body.append(info, steps, raw);
      item.append(body);
    }
    list.append(item);
  }
}

let stepsRendered = '';
async function refreshTranscript(session) {
  const pane = $('open-steps');
  if (!pane) return;
  try {
    const response = await fetch(`/api/turns/${encodeURIComponent(session)}/transcript`);
    // 404 here is "no such turn", which is worth showing; the file simply not
    // existing yet comes back 200 with a reason, and is not an error.
    if (!response.ok) { pane.textContent = await response.text(); return; }
    const {rows, reason} = await response.json();
    // Same discipline as the turn list: rebuilding an unchanged pane every three
    // seconds destroys the reader's selection and their place in a long turn.
    const signature = session + '|' + (reason || '') + '|' + rows.length + '|'
      + (rows.length ? rows[rows.length - 1].text.length : 0);
    if (signature === stepsRendered) return;
    stepsRendered = signature;
    const atBottom = pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 24;
    pane.textContent = '';
    if (!rows.length) {
      const empty = document.createElement('p');
      empty.className = 'turn-note';
      empty.textContent = reason || 'This turn recorded no steps.';
      pane.append(empty);
      return;
    }
    for (const row of rows) {
      const line = document.createElement('div');
      line.className = `t ${row.kind}`;
      // textContent, always. Every row here is a model's output or the output of
      // a command a model chose to run, and neither is ever this page's markup.
      line.textContent = row.kind === 'cmd' ? `$ ${row.text}` : row.text;
      pane.append(line);
    }
    if (atBottom) pane.scrollTop = pane.scrollHeight;
  } catch (error) { pane.textContent = error.message; }
}

async function refreshLog(session) {
  const pane = $('open-log');
  if (!pane) return;
  try {
    const response = await fetch(`/api/turns/${encodeURIComponent(session)}/log`);
    // A 404 body says "No log for that turn", which is the right thing to show.
    const text = await response.text();
    // Pin to the bottom only if the reader was already there, so scrolling back
    // through a running turn's log is not yanked away every three seconds.
    const atBottom = pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 24;
    pane.textContent = text.trimEnd() || '(nothing yet)';
    if (atBottom) pane.scrollTop = pane.scrollHeight;
  } catch (error) { pane.textContent = error.message; }
}

async function refreshTurns() {
  clearTimeout(turnsTimer);
  if ($('agent').hidden) return;    // only the visible pane polls
  try {
    const response = await fetch('/api/turns');
    if (response.status === 401) { location.href = '/login'; return; }
    if (!response.ok) throw new Error('Could not read the turn list.');
    const {turns} = await response.json();
    const running = turns.some(turn => turn.exit === null);
    // The header, the Send button and the turn badge all come from /api/status,
    // which the game tab polls every 15 seconds. Left to that, a finished turn
    // leaves Send greyed out and "a turn is running" on screen for up to another
    // fifteen -- so the moment this list says the turn is over, go and ask.
    if (busyLast && !running) update();
    busyLast = running;
    renderTurns(turns);
    if (openSession) await Promise.all([refreshTranscript(openSession),
                                        refreshLog(openSession)]);
    // The same discipline as the game tab: poll while something is actually
    // changing, and stop when it is not. A finished list is static, and a
    // forgotten tab must not hold a container awake.
    if (running) turnsTimer = setTimeout(refreshTurns, 3000);
  } catch (error) { note(error.message); }
}

$('ask').onsubmit = async event => {
  event.preventDefault();
  const instruction = $('instruction').value.trim();
  if (!instruction) return;
  sending = true; syncAsk();
  try {
    const response = await fetch('/api/turn', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({instruction}),
    });
    const body = await response.text();
    if (!response.ok) throw new Error(body.trim() || 'The turn was refused.');
    $('instruction').value = '';
    openSession = JSON.parse(body).session;   // watch the one just started
  } catch (error) {
    sending = false;
    note(error.message);
    return;
  }
  sending = false;
  await update();          // the header's turn count, and the Send button
  await refreshTurns();
};
// STOPPING A TURN. No confirmation: what the agent has already done to the
// fortress is done and stays done, so there is nothing here to be sorry about
// afterwards. The turn's own record will say it was stopped and what that
// means, which is the honest place for it -- not a dialog guessing in advance.
//
// It aims at a NAMED session rather than "the running turn", so a click that
// crosses with a turn ending gets a plain 404 about a turn that is no longer
// running instead of stopping whatever started next.
$('stop').onclick = async () => {
  const turn = latest && latest.turn;
  if (!turn) return;
  stopping = true; syncAsk();
  try {
    const response = await fetch(`/api/turns/${encodeURIComponent(turn.session)}/stop`,
                                {method: 'POST'});
    const body = (await response.text()).trim();
    // 404 is the crossing race and not a failure worth alarming anyone with:
    // the turn they wanted stopped is already over.
    if (!response.ok && response.status !== 404) {
      throw new Error(body || 'The turn could not be stopped.');
    }
  } catch (error) {
    note(error.message);
  } finally {
    stopping = false;
    await update();
    await refreshTurns();
  }
};
// Ctrl/Cmd+Enter sends, because an instruction is often two lines.
$('instruction').onkeydown = event => {
  if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) $('ask').requestSubmit();
};
$('tab-fortress').onclick = () => show('fortress');
$('tab-agent').onclick = () => show('agent');
// THE PANEL STARTS OPEN on a desktop. Asking for it every visit is the tab
// switch again with an extra step, and the point of the panel is that the
// player never has to choose between watching the fortress and watching the
// agent. `false` keeps the keyboard on the game: see show().
if (split.matches && remembered() !== 'closed') show('agent', false);
else syncTabRoles();

$('save').onclick = async () => { $('save').disabled = true; await action('/api/save'); };
$('retry').onclick = () => action('/api/backup');
$('resume').onclick = () => { attempts = 0; autoStart = true; tick(); };
// FULLSCREEN TAKES THE WHOLE PAGE, NOT THE GAME.
//
// This asked `#screen` for fullscreen, which is the obvious reading of "make
// the game bigger" and is wrong: a fullscreen element is the only thing drawn,
// so the header went with it and the tabs -- the only way to reach the agent --
// could not be got back without leaving fullscreen. On a phone in landscape
// that is not an edge case, it is the normal way to use the page: fullscreen is
// the only way to be rid of the browser's own bar, so the player is in it all
// the time. Fullscreening the document keeps the header and loses only the
// browser.
//
// An iPhone has no requestFullscreen for anything but a video, so on iOS this
// button can only ever produce an error banner. Installing the page to the home
// screen is what gives it the whole screen there, which is what the manifest is
// for. Hide the button rather than leave a control that cannot work.
const page = document.documentElement;
if (!page.requestFullscreen) $('fullscreen').hidden = true;
// It toggles. Android's way out of fullscreen is a swipe most people do not
// know, and a button that can only go one way is a door that only opens.
$('fullscreen').onclick = () => (document.fullscreenElement
  ? document.exitFullscreen()
  : page.requestFullscreen()).catch(error => fail(error.message));
document.addEventListener('fullscreenchange', () => {
  const on = !!document.fullscreenElement;
  $('fullscreen').textContent = on ? '\u2715' : '\u26f6';
  $('fullscreen').title = $('fullscreen').ariaLabel = on ? 'Leave fullscreen' : 'Fullscreen';
});
await tick();
