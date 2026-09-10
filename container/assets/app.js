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
  screen.addEventListener('connect', () => {
    attempts = 0; $('overlay').hidden = true; screen.focus();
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
$('fullscreen').onclick = () => $('screen').requestFullscreen().catch(error => fail(error.message));
await tick();
