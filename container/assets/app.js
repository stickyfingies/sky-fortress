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
    fail(state.error || '');
    latest = state;
    $('busy').hidden = !state.turns;
    showLock(state.screen);
    syncAsk();
    return state;
  } catch(error) { fail(error.message); return null; }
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
  timer = setTimeout(tick, state && state.turns ? 1000 : 15000);
}

// -- tabs -------------------------------------------------------------------
//
// A tab switch is a CSS class and nothing else. It does not disconnect the
// screen (viewer_joined/left counts sockets, and dropping to zero starts the
// park countdown under a player who is still there) and it does not resize the
// screen's box, so noVNC's scaling never has to survive a hidden pane.
function show(tab) {
  document.body.className = `tab-${tab}`;
  for (const name of ['fortress', 'agent']) {
    $(`tab-${name}`).setAttribute('aria-selected', String(name === tab));
  }
  $('agent').hidden = tab !== 'agent';
  if (tab === 'agent') {
    // Keystrokes belong to the instruction box now. Without this noVNC keeps
    // the keyboard and typing an order plays it into the game instead.
    if (rfb) rfb.blur();
    $('instruction').focus();
    refreshTurns();
  } else {
    clearTimeout(turnsTimer);       // nothing on this tab is watching them
    if (rfb) rfb.focus();
  }
}

// -- the agent pane ---------------------------------------------------------

function syncAsk() {
  const playing = latest && latest.phase === 'playing';
  const busy = latest && latest.turns > 0;
  $('send').disabled = sending || !playing || busy;
  if (sending) return note('Sending…');
  if (busy) return note('A turn is running. One at a time — they would undo each other.');
  if (!playing) return note('Start the fortress on the Fortress tab first.');
  note('The agent plays the fortress. It will not narrate what happened.');
}
function note(text) { $('ask-note').textContent = text; }

function stateOf(turn) {
  if (turn.exit === null) return ['running', 'running'];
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
      refreshTurns();
    };
    item.append(head);
    if (turn.session === openSession) {
      const body = document.createElement('div');
      body.className = 'turn-body';
      const info = document.createElement('p');
      info.className = 'turn-note';
      info.textContent = turn.exit === null ? 'Running…'
        : `Finished ${when(turn.finished)} · save: ${turn.save ?? 'not attempted'}`;
      const log = document.createElement('pre');
      log.className = 'turn-log';
      log.id = 'open-log';
      log.textContent = 'Loading…';
      body.append(info, log);
      item.append(body);
    }
    list.append(item);
  }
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
    if (openSession) await refreshLog(openSession);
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
// Ctrl/Cmd+Enter sends, because an instruction is often two lines.
$('instruction').onkeydown = event => {
  if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) $('ask').requestSubmit();
};
$('tab-fortress').onclick = () => show('fortress');
$('tab-agent').onclick = () => show('agent');

$('save').onclick = async () => { $('save').disabled = true; await action('/api/save'); };
$('retry').onclick = () => action('/api/backup');
$('resume').onclick = () => { attempts = 0; autoStart = true; tick(); };
// ---- TEMPORARY: A GEOMETRY PROBE FOR ONE BUG, TO BE DELETED --------------
//
// The player reports on an installed copy that the header is there until the
// game connects and then is not. It does not reproduce in an emulated phone at
// any viewport, standalone or not, and neither of the two mechanisms that could
// hide a header without moving its box -- a fullscreen top layer, and focus()
// scrolling the page -- is doing it. So the page says what it can see, on the
// device that has the fault, over the game where it stays readable. Everything
// here is read-only and local; nothing is sent anywhere.
(() => {
  const probe = document.createElement('p');
  probe.id = 'probe';
  $('screen').append(probe);
  const insets = document.createElement('div');
  insets.style.cssText = 'position:fixed;top:0;left:0;width:0;height:0;'
    + 'padding:env(safe-area-inset-top) env(safe-area-inset-right) '
    + 'env(safe-area-inset-bottom) env(safe-area-inset-left)';
  document.body.append(insets);
  const mode = () => ['fullscreen','standalone','minimal-ui','browser']
    .find(m => matchMedia(`(display-mode: ${m})`).matches) ?? '?';
  const say = () => {
    const header = document.querySelector('header').getBoundingClientRect();
    const tab = $('tab-agent').getBoundingClientRect();
    const hit = document.elementFromPoint(tab.left + tab.width / 2, tab.top + tab.height / 2);
    const canvas = document.querySelector('#screen canvas');
    const pad = getComputedStyle(insets);
    const r = box => `${Math.round(box.left)},${Math.round(box.top)} ${Math.round(box.width)}x${Math.round(box.height)}`;
    probe.textContent = [
      `win ${innerWidth}x${innerHeight} dm=${mode()}`,
      `vv ${Math.round(visualViewport.width)}x${Math.round(visualViewport.height)}`
        + `@${Math.round(visualViewport.offsetTop)} sc=${Math.round(visualViewport.scale * 100)}%`,
      `body ${document.body.scrollHeight} scrollY ${Math.round(scrollY)}`,
      `hdr ${r(header)}`,
      `tab ${r(tab)} hit=${hit ? (hit.id || hit.tagName) : 'none'}`,
      `cv ${canvas ? r(canvas.getBoundingClientRect()) : 'none'}`,
      `fs=${document.fullscreenElement ? (document.fullscreenElement.id || 'html') : 'no'}`,
      `inset ${parseInt(pad.paddingTop)}/${parseInt(pad.paddingRight)}`
        + `/${parseInt(pad.paddingBottom)}/${parseInt(pad.paddingLeft)}`,
    ].join('  ');
  };
  say();
  for (const event of ['resize', 'scroll', 'orientationchange', 'fullscreenchange'])
    addEventListener(event, say, true);
  visualViewport.addEventListener('resize', say);
  visualViewport.addEventListener('scroll', say);
  setInterval(say, 400);
})();
// ---- end of the temporary probe ------------------------------------------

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
