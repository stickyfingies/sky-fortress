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
    return state;
  } catch(error) { fail(error.message); return null; }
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
  screen.addEventListener('connect', () => { attempts = 0; $('overlay').hidden = true; screen.focus(); });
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
  else { overlay('Could not start the game.', 'Try again'); clearTimeout(timer); timer = setTimeout(tick, 15000); }
}

async function tick() {
  const state = await update();
  clearTimeout(timer);
  if (state && !starting && !rfb) {
    // Opening the page should put you in the game, not in front of buttons.
    if (autoStart && STARTABLE.includes(state.phase)) return start();
    if (state.phase === 'playing' && attempts <= 5) return connect();
    const canPlay = STARTABLE.includes(state.phase);
    overlay(canPlay ? 'Ready when you are.' : labels[state.phase] || state.phase,
            canPlay ? 'Play' : 'Reconnect');
    // Polling counts as container activity, so it stops once nothing can change
    // without a click; a forgotten tab must not pin a container awake.
    if (IDLE.includes(state.phase)) return;
  }
  timer = setTimeout(tick, 15000);
}

$('save').onclick = async () => { $('save').disabled = true; await action('/api/save'); };
$('retry').onclick = () => action('/api/backup');
$('resume').onclick = () => { attempts = 0; autoStart = true; tick(); };
$('fullscreen').onclick = () => $('screen').requestFullscreen().catch(error => fail(error.message));
await tick();
