import { chromium } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
const origin = process.env.TEST_ORIGIN || 'http://localhost:8787';
// A printed FAIL that exits 0 is the silent failure this repo exists to avoid.
let failed = false;
const bad = message => { failed = true; console.log('FAIL: ' + message); };
// CHROMIUM=<path> for a system browser; otherwise Playwright's own download.
const chromiumPath = process.env.CHROMIUM ?? '/sbin/chromium';
const launch = {headless:true, args:['--no-sandbox']};
if (existsSync(chromiumPath)) launch.executablePath = chromiumPath;
const browser = await chromium.launch(launch);
try {
  const view = {width:1440,height:1100};
  const page = await browser.newPage({viewport:view});
  page.on('pageerror', error => console.log('PAGE ERROR', error.message));
  page.on('console', message => message.type() === 'error' && console.log('CONSOLE ERROR', message.text()));
  await page.goto(origin);
  if (!process.env.DIRECT_CONTAINER) {
    const token = (await readFile('.dev.vars','utf8')).trim().split('=')[1];
    await page.locator('#token').fill(token);
    await page.getByRole('button',{name:'Enter fortress'}).click();
    await page.waitForURL(origin + '/');
  }
  // Nothing is clicked: the page starts the game and connects the screen on its
  // own, so a hidden overlay is proof the whole path worked unattended.
  await page.waitForSelector('#overlay', {state:'hidden', timeout:180000});
  await page.waitForTimeout(4000);
  await page.screenshot({path:'/tmp/fortress-browser.png'});
  console.log('Status:', await page.evaluate(async () => (await fetch('/api/status')).json()));
  const box = await page.locator('#screen').boundingBox();
  const share = (box.width * box.height) / (view.width * view.height) * 100;
  console.log(`Screen ${Math.round(box.width)}x${Math.round(box.height)} = ${share.toFixed(1)}% of viewport`);
  if (await page.evaluate(() => document.documentElement.scrollHeight > window.innerHeight)) {
    console.log('WARN: page scrolls vertically; chrome is stealing game space');
  }

  // THE SIDE PANEL, AND THE HAZARD IT INHERITS.
  //
  // Wide and with a mouse, the agent is a column BESIDE the game rather than a
  // tab in front of it, so the invariant this block used to assert -- the
  // canvas keeps its exact box when the agent shows -- is no longer what should
  // happen. What has to hold is the thing that invariant was protecting.
  //
  // noVNC re-scales its canvas from a ResizeObserver on its own container, and
  // nothing in this page ever tells it to. So: the panel must make the picture
  // genuinely narrower (a canvas that ignored it would be drawn underneath it),
  // the picture must keep DF's 1280x800 shape while it is narrow, and closing
  // the panel must give it back exactly as it was. `display:none` is still
  // forbidden -- it would take the container to zero -- but the page now leans
  // on this observer under a mouse for the first time, so it is measured here
  // rather than inherited from the key rail's word.
  //
  // The panel is open at load in a fresh profile, so this runs open -> closed
  // -> open.
  const ratio = box => box.width / box.height;
  const DF = 1280 / 800;
  await page.waitForSelector('#agent', {state:'visible'});
  const panel = await page.locator('#agent').boundingBox();
  const open = await page.locator('#screen canvas').boundingBox();
  await page.locator('#tab-fortress').click();
  await page.waitForSelector('#agent', {state:'hidden'});
  await page.waitForTimeout(1200);
  const closed = await page.locator('#screen canvas').boundingBox();
  await page.locator('#tab-agent').click();
  await page.waitForSelector('#agent', {state:'visible'});
  await page.waitForTimeout(1200);
  const reopened = await page.locator('#screen canvas').boundingBox();
  const same = (a, b) => Math.abs(a.width - b.width) < 2 && Math.abs(a.height - b.height) < 2;
  const size = box => `${Math.round(box.width)}x${Math.round(box.height)}`;
  console.log(`Panel ${Math.round(panel.width)}px; canvas beside it ${size(open)}`
    + ` -> panel closed ${size(closed)} -> open again ${size(reopened)}`);
  if (panel.width < 300) bad('the agent did not take a column beside the game');
  if (closed.width - open.width < panel.width / 2) {
    bad('the game did not re-scale when the panel opened, so it is drawn under it');
  }
  for (const [when, seen] of [['open', open], ['closed', closed]]) {
    if (Math.abs(ratio(seen) - DF) > 0.02) {
      bad(`the game lost DF's shape with the panel ${when}: ${ratio(seen).toFixed(3)} not ${DF}`);
    }
  }
  if (!same(open, reopened)) bad('the game did not come back the same size when the panel reopened');
  // Geometry alone cannot see this one: a `visibility:hidden` element still has
  // a box, so the whole measurement above would pass on a page that had left
  // the tab rule in place and simply stopped drawing the game.
  if (!await page.locator('#screen canvas').isVisible()) bad('the game is not being drawn beside the panel');

  // THE PANEL'S OWN HAZARD IS THE KEYBOARD. With one pane at a time, opening
  // the agent was the whole answer. Side by side, the player moves between them
  // by clicking, nothing but DOM focus arbitrates who gets the keystroke, and a
  // stray keystroke in DF is a real command -- typing an order into the game
  // would play it.
  await page.locator('#instruction').click();
  let focused = await page.evaluate(() => document.activeElement?.tagName.toLowerCase());
  console.log('Focus after clicking the instruction box:', focused);
  if (focused !== 'textarea') bad('an order typed into the panel would have gone to the game');
  await page.locator('#screen canvas').click({position:{x:20, y:20}});
  focused = await page.evaluate(() => document.activeElement?.tagName.toLowerCase());
  console.log('Focus after clicking the game:', focused);
  if (focused !== 'canvas') bad('clicking the game did not give it the keyboard back');

  // The socket must survive all of that: viewers dropping to zero starts the
  // park countdown under a player who is still sitting there.
  const viewers = (await page.evaluate(async () => (await fetch('/api/status')).json())).viewers;
  console.log('Viewers after opening and closing the panel:', viewers);
  if (viewers < 1) bad('opening the panel dropped the screen connection');

  // THE CHOICE HAS TO SURVIVE A RELOAD, because that is the only thing that
  // makes closing the panel worth anything: a player who wants the whole
  // window for the game would otherwise close it again on every visit, which
  // is the tab switch back with an extra step. It is one `localStorage` read
  // at load, and a check that only ever ran in a fresh profile never touched
  // it -- so close it here, both ways.
  await page.locator('#tab-fortress').click();
  await page.waitForSelector('#agent', {state:'hidden'});
  await page.reload({waitUntil:'load'});
  await page.waitForSelector('#screen canvas', {state:'visible'});
  await page.waitForTimeout(1200);
  const shutAfterReload = await page.locator('#agent').isHidden();
  console.log('Panel closed, then reloaded -> still closed:', shutAfterReload);
  if (!shutAfterReload) bad('closing the panel did not survive a reload');
  await page.locator('#tab-agent').click();
  await page.waitForSelector('#agent', {state:'visible'});
  await page.reload({waitUntil:'load'});
  await page.waitForSelector('#screen canvas', {state:'visible'});
  await page.waitForTimeout(1200);
  const openAfterReload = await page.locator('#agent').isVisible();
  console.log('Panel open, then reloaded -> still open:', openAfterReload);
  if (!openAfterReload) bad('the panel did not come back open after a reload');

  // And the pane itself does something.
  await page.locator('#tab-agent').click();
  await page.waitForSelector('#instruction', {state:'visible'});
  await page.screenshot({path:'/tmp/fortress-agent-tab.png'});
  console.log('Agent tab note:', (await page.locator('#ask-note').textContent()).trim());
  console.log('Send enabled:', !(await page.locator('#send').isDisabled()));
  // NO TURN, NO STOP BUTTON. A stop control that is always on screen is a
  // control that is usually a lie, and this is the one thing about it a browser
  // can check here: SMOKE_TURN is known-red in this container (it has no
  // fortress), so nothing below will ever press it. `isVisible` and not a
  // geometry check, for the reason arm (b) of the panel work found out -- a
  // hidden-but-laid-out element still has a box.
  const stopShown = await page.locator('#stop').isVisible();
  console.log('Stop button visible with no turn running:', stopShown);
  if (stopShown) bad('the stop button is offered when there is no turn to stop');

  // SMOKE_TURN=1 sends a real instruction through the pane. Off by default and
  // deliberately: against a deployed service this hands someone's fortress to
  // the agent. Run it against a container started with PLAY_BIN=/bin/echo.
  //
  // KNOWN RED as of the per-fortress harness layout (EXECUTIVE-CORE.md 11.6):
  // a turn is filed under the fortress it ran against, so POST /api/turn now
  // refuses with 409 when none is loaded -- and the container check.sh starts
  // for tier 3 has no fortress in it. Everything below waits for a turn row
  // that will never appear. Fixing it means giving the UI container a restored
  // fixture, which is a change to what tier 3 costs; until then this block is
  // known to fail and is not evidence of a UI regression.
  if (process.env.SMOKE_TURN === '1') {
    await page.locator('#instruction').fill('dig us a dining hall');
    await page.locator('#send').click();
    const row = page.locator('#turns li').first();
    await row.waitFor({timeout:30000});
    await page.waitForFunction(
      () => document.querySelector('.turn-state')?.textContent !== 'running', null, {timeout:60000});
    console.log('Turn row:', (await row.locator('.turn-head').textContent()).replace(/\s+/g,' ').trim());
    // Sending opens the new turn on its own -- the point of the pane is watching
    // the turn, not hunting for it -- so this asserts rather than clicks. What
    // opens is the STEPS pane: what the agent did, read out of pi's session
    // file. The log is what the turn PRINTED, which under PLAY_BIN=/bin/echo is
    // the whole of it, and it now sits behind a fold.
    await page.locator('.turn-steps').waitFor({timeout:15000});
    await page.locator('.turn-raw > summary').click();
    await page.locator('.turn-log').waitFor({timeout:15000});
    await page.waitForFunction(() => document.querySelector('.turn-log')?.textContent.includes('==='),
                               null, {timeout:15000});
    const log = await page.locator('.turn-log').textContent();
    console.log('Turn log:', JSON.stringify(log.trim()));
    if (!log.includes('=== exit 0 ===')) bad('the turn log did not show an exit marker');
    // Send comes back on its own once the turn is over, without waiting for the
    // 15-second status poll.
    await page.waitForFunction(() => !document.getElementById('send').disabled,
                               null, {timeout:8000}).catch(() => bad('Send stayed disabled after the turn ended'));
    await page.screenshot({path:'/tmp/fortress-agent-tab.png'});
    // And the row folds away again.
    await row.locator('.turn-head').click();
    await page.locator('.turn-log').waitFor({state:'detached', timeout:8000})
      .catch(() => bad('the turn log would not collapse'));
    // The list must go quiet once nothing is running: a pane that keeps polling
    // is a forgotten tab holding a container awake, which this page fixed once.
    const counted = await page.evaluate(async () => {
      let calls = 0;
      const real = window.fetch;
      window.fetch = (...args) => { if (String(args[0]).includes('/api/turns')) calls++; return real(...args); };
      await new Promise(done => setTimeout(done, 9000));
      window.fetch = real;
      return calls;
    });
    console.log('Turn-list polls in 9s with nothing running:', counted);
    if (counted > 0) bad('the agent pane keeps polling after every turn has finished');
  }

  await page.locator('#tab-fortress').click();
  // Status polling has to survive the screen connecting. It once did not: tick()
  // ended in `return connect()`, so the moment the picture arrived the page stopped
  // asking the server anything -- and the lock banner, which is the only warning a
  // player gets that their own input is off, could never appear.
  const polls = await page.evaluate(async () => {
    let calls = 0;
    const real = window.fetch;
    window.fetch = (...args) => { if (String(args[0]).includes('/api/status')) calls++; return real(...args); };
    await new Promise(done => setTimeout(done, 18000));
    window.fetch = real;
    return calls;
  });
  console.log('Status polls in 18s with the screen connected:', polls);
  if (polls < 1) bad('the page stopped asking for status once the screen connected');
  console.log('Browser stream connected; screenshot: /tmp/fortress-browser.png');

  // A PHONE, AND WHETHER A THUMB CAN ACTUALLY PLAY.
  //
  // Needs a container to look inside: the only honest witness for "the tap
  // landed" is DF's own idea of what screen it is on and where its cursor is,
  // which is the same standard step 11 held the agent's presses to. SMOKE_BOX
  // names it; without one this section is skipped, because against a deployed
  // service there is nothing to ask.
  await installable(page);
  await fullscreenKeepsTheTabs(page);
  await thePageCannotScroll(page);
  if (process.env.SMOKE_BOX) await playWithAThumb(process.env.SMOKE_BOX);
  if (process.env.SMOKE_BOX) await theKeysAPhoneCannotType(process.env.SMOKE_BOX);
} finally { await browser.close(); }

// WHAT MAKES IT AN APP ON A PHONE RATHER THAN A TAB.
//
// All of it is declaration, which is exactly why it is worth checking: a
// manifest with a typo in it does not throw, it simply means no install
// prompt ever appears and nobody can tell you why.
async function installable(page) {
  const href = await page.locator('link[rel=manifest]').getAttribute('href');
  console.log('Manifest link:', href);
  if (href !== '/manifest.webmanifest') {
    // Scope defaults to the manifest's own directory, so one served from
    // /assets/ would scope the installed app to /assets/ and open every real
    // page in a browser tab instead.
    bad(`the manifest is not served from the root (${href})`);
    return;
  }
  const manifest = await page.evaluate(async () => {
    const response = await fetch('/manifest.webmanifest');
    return {type: response.headers.get('content-type'), body: await response.json()};
  });
  console.log('Manifest:', manifest.type, JSON.stringify(manifest.body).slice(0, 90) + '…');
  for (const [field, want] of [['start_url','/'], ['scope','/'], ['display','standalone'],
                               ['orientation','landscape']]) {
    if (manifest.body[field] !== want) bad(`manifest ${field} is ${manifest.body[field]}, not ${want}`);
  }
  if (!manifest.body.name || !manifest.body.short_name) bad('the manifest has no name');
  // Chrome wants a 192 and a 512, and every one of them has to actually load:
  // an icon that 404s takes the install prompt with it.
  const sizes = (manifest.body.icons ?? []).map(icon => icon.sizes);
  for (const want of ['192x192', '512x512']) {
    if (!sizes.includes(want)) bad(`the manifest declares no ${want} icon`);
  }
  if (!(manifest.body.icons ?? []).some(icon => icon.purpose === 'maskable')) {
    bad('no maskable icon, so a launcher will letterbox it');
  }
  const loaded = await page.evaluate(async icons => Promise.all(icons.map(icon =>
    new Promise(done => {
      const image = new Image();
      image.onload = () => done(`${icon.src} ${image.naturalWidth}x${image.naturalHeight}`);
      image.onerror = () => done(`${icon.src} FAILED`);
      image.src = icon.src;
    }))), manifest.body.icons);
  console.log('Icons:', loaded.join(', '));
  for (const line of loaded) if (line.includes('FAILED')) bad(`an icon in the manifest does not load: ${line}`);
  const apple = await page.locator('link[rel="apple-touch-icon"]').getAttribute('href');
  console.log('apple-touch-icon:', apple);
  if (!apple) bad('no apple-touch-icon, so an iPhone home screen gets a screenshot of the page');

  // AND DELIBERATELY NO SERVICE WORKER.
  //
  // Chrome's install criteria no longer ask for one, and this page has a
  // standing rule that its markup and its code redeploy together -- which is
  // why /assets/ is served `no-cache`. A worker that cached app.js would hand
  // a browser new markup with its own stale code, which is the exact bug that
  // rule exists to prevent. If one is ever added it must cache nothing, and
  // this check is what will make someone say so out loud.
  const workers = await page.evaluate(() =>
    navigator.serviceWorker ? navigator.serviceWorker.getRegistrations().then(r => r.length) : 0);
  console.log('Service workers registered:', workers);
  if (workers > 0) bad('a service worker is registered; it can serve stale code after a redeploy');
}

// A PAGE THAT CAN SCROLL IS A PAGE THAT WILL.
//
// The header left the screen on an installed copy on Android, and the probe
// caught it: `win 879x360 ... body 416 scrollY 32 hdr 0,-32`. In a standalone
// PWA with viewport-fit=cover the dynamic viewport is the whole SCREEN, system
// bars included, so `height: 100dvh` made the page 56 px taller than the phone
// could show -- and then the focus() on connect scrolled the game's top edge to
// the top of the viewport, carrying the header exactly its own height off the
// screen.
//
// THIS CHECK CANNOT SEE THAT FAULT. Emulation has no such gap: dvh and
// innerHeight agree here, and Chromium offers no way to make them disagree
// (`Emulation.setSafeAreaInsets` does not exist in this build, and overriding
// screenHeight does not move dvh). What it can see is whether the fix is still
// WIRED -- that the page takes its height from --app-height rather than from
// dvh -- which is the part a later edit would quietly undo. The fault itself is
// confirmed on the device, by the probe, and nowhere else.
async function thePageCannotScroll(page) {
  const state = await page.evaluate(() => ({
    innerHeight, height: Math.round(document.body.getBoundingClientRect().height),
    variable: document.documentElement.style.getPropertyValue('--app-height'),
    scrollHeight: document.scrollingElement.scrollHeight, scrollY,
    headerTop: Math.round(document.querySelector('header').getBoundingClientRect().top),
  }));
  console.log('Height:', JSON.stringify(state));
  if (state.variable !== `${state.innerHeight}px`) {
    bad(`--app-height is "${state.variable}", not the ${state.innerHeight}px the screen can show`);
  }
  if (state.scrollHeight > state.innerHeight) bad('the page is taller than the viewport, so it can scroll');
  if (state.scrollY !== 0 || state.headerTop !== 0) bad(`the page is scrolled (scrollY ${state.scrollY}, header at ${state.headerTop})`);

  // And the variable is really what governs: move it and the page must follow.
  // On the phone it was dvh that won, which is exactly the failure this catches.
  const followed = await page.evaluate(() => {
    const root = document.documentElement;
    root.style.setProperty('--app-height', (innerHeight - 40) + 'px');
    const height = Math.round(document.body.getBoundingClientRect().height);
    root.style.setProperty('--app-height', innerHeight + 'px');
    return height;
  });
  console.log(`Height: the body follows --app-height (${state.innerHeight - 40} asked, ${followed} got)`);
  if (followed !== state.innerHeight - 40) {
    bad(`the body ignores --app-height (${followed}px when asked for ${state.innerHeight - 40}px)`);
  }
}

// FULLSCREEN MUST NOT COST THE PLAYER THE TABS.
//
// It did. `#screen.requestFullscreen()` reads as "make the game bigger" and
// means "draw nothing but the game": the header went with it, and the tabs are
// the only route to the agent. On a phone that is not a corner -- fullscreen is
// the only way to be rid of the browser's own bar in landscape, so it is where
// the player lives. The check is on the tabs being REACHABLE, not on which
// element is fullscreen, because the second one is the implementation and the
// first one is the complaint.
//
// AND IT ASKS `elementFromPoint`, NOT `getBoundingClientRect`. The first
// version of this check measured the header's box and passed the broken build:
// a fullscreen element is promoted to the TOP LAYER, where it paints over
// everything while leaving every other layout box exactly where it was. The
// header was 38 px tall at y=0 and completely invisible. Geometry cannot see
// the top layer; hit testing can, and hit testing is also the question a thumb
// is asking.
async function fullscreenKeepsTheTabs(page) {
  const seen = () => page.evaluate(() => {
    const tab = document.querySelector('#tab-agent');
    const box = tab.getBoundingClientRect();
    const name = node => node ? (node.id || node.tagName.toLowerCase()) : null;
    const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
    return {full: !!document.fullscreenElement,
            fullscreen: name(document.fullscreenElement),
            tab: `${Math.round(box.left)},${Math.round(box.top)} ${Math.round(box.width)}x${Math.round(box.height)}`,
            inView: box.top >= 0 && box.bottom <= innerHeight && box.left >= 0 && box.right <= innerWidth,
            hit: name(hit),
            reachable: !!hit && (hit === tab || tab.contains(hit)),
            label: document.querySelector('#fullscreen').title};
  });
  await page.click('#fullscreen');
  await page.waitForFunction(() => !!document.fullscreenElement, null, {timeout: 5000})
    .catch(() => bad('the fullscreen button did not enter fullscreen'));
  const on = await seen();
  console.log('Fullscreen:', JSON.stringify(on));
  if (on.full) {
    if (!on.inView) bad(`the Agent tab is off screen in fullscreen (${on.tab})`);
    if (!on.reachable) bad(`the Agent tab cannot be touched in fullscreen: ${on.hit} is over it`);
    // The label is repainted by a `fullscreenchange` handler, and that event is
    // delivered after `document.fullscreenElement` is already set -- so reading
    // it in the same breath as the flag is a race, and it passed until a couple
    // of extra timers on the page shifted the timing. Wait for it instead: the
    // claim is that the button relabels itself promptly, not that it has
    // relabelled itself by the time the flag flips.
    await page.waitForFunction(() => /leave/i.test(document.querySelector('#fullscreen').title),
                               null, {timeout: 2000})
      .catch(async () => bad(`the fullscreen button still says "${(await seen()).label}" while fullscreen`));
  }

  // And it has to let go again. Android's way out is a swipe most people do not
  // know about, so a button that only ever enters is a door that only opens.
  // A click that cannot land is the same fault as above wearing a stack trace,
  // so it is caught and named rather than allowed to end the run.
  try {
    await page.click('#fullscreen', {timeout: 5000});
  } catch {
    bad('the fullscreen button itself could not be clicked while fullscreen');
    await page.evaluate(() => document.exitFullscreen()).catch(() => {});
  }
  await page.waitForFunction(() => !document.fullscreenElement, null, {timeout: 5000})
    .catch(() => bad('the page stayed fullscreen'));
  const off = await seen();
  console.log('Back out:', JSON.stringify(off));
  if (off.full) bad('the fullscreen button does not toggle back');
  if (!off.reachable) bad(`the Agent tab is unreachable even outside fullscreen: ${off.hit}`);
}

// THE KEYS A PHONE CANNOT TYPE.
//
// A soft keyboard has no Escape and no arrows, and DF needs both, so they are
// buttons in the margins beside the game. Two things have to hold and they are
// different in kind. THE MAPPING has to match the game: every button names a DF
// action in `data-bind`, and this reads data/init/interface.txt out of the
// container and compares -- so a rebind, or a wrong guess about which key does
// what, fails here rather than under a thumb. THE PIPE has to work: one key is
// pressed for real and DF is asked whether it landed, because a button that
// sends a keysym into a closed socket looks exactly like one that works.
async function theKeysAPhoneCannotType(box) {
  const dfhack = argument => execFileSync('docker', ['exec', box, 'sh', '-c',
      `cd /opt/df && ./dfhack-run ${argument} 2>&1`], {encoding:'utf8'})
    .replace(/\x1b\[[0-9;]*m/g, '').split('\n')
    .filter(line => !/_S_create_c_locale/.test(line)).join('\n').trim();
  const focus = () => dfhack(`lua 'print(reqscript("dfkit/gui").focus())'`);

  // DF's own bindings, read from the game rather than remembered.
  const text = execFileSync('docker', ['exec', box, 'cat', '/opt/df/data/init/interface.txt'],
                            {encoding: 'utf8'});
  const bindings = {};
  let bind = null;
  for (const line of text.split('\n')) {
    const starts = line.match(/^\[BIND:([A-Z_0-9]+):/);
    if (starts) { bind = starts[1]; bindings[bind] ??= []; continue; }
    if (!bind) continue;
    const key = line.match(/^\[KEY:(.)\]/);
    if (key) { bindings[bind].push(`KEY:${key[1]}`); continue; }
    const sym = line.match(/^\[SYM:(\d+):([^\]]+)\]/);
    if (sym) bindings[bind].push(`SYM:${sym[1]}:${sym[2]}`);
  }
  const SYM_NAME = {Escape: 'ESC', Enter: 'Enter', Space: 'Space'};

  const phone = await browser.newContext({viewport:{width:879,height:360},
    hasTouch:true, isMobile:true, deviceScaleFactor:3});
  const page = await phone.newPage();
  try {
    await page.goto(origin);
    if (!process.env.DIRECT_CONTAINER) {
      const token = (await readFile('.dev.vars','utf8')).trim().split('=')[1];
      await page.locator('#token').fill(token);
      await page.getByRole('button',{name:'Enter fortress'}).click();
    }
    await page.waitForSelector('#overlay', {state:'hidden', timeout:180000});
    await page.waitForTimeout(3000);

    const buttons = await page.evaluate(() => [...document.querySelectorAll('#pad button')]
      .map(button => {
        const box = button.getBoundingClientRect();
        return {bind: button.dataset.bind, key: button.dataset.key ?? null,
                code: button.dataset.code, label: button.getAttribute('aria-label'),
                shown: getComputedStyle(button).display !== 'none' && box.width > 0,
                x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
                w: Math.round(box.width), h: Math.round(box.height),
                inside: box.left >= 0 && box.top >= 0 && box.right <= innerWidth && box.bottom <= innerHeight,
                rect: `${Math.round(box.left)},${Math.round(box.top)} ${Math.round(box.width)}x${Math.round(box.height)}`};
      }));
    console.log(`Keys: ${buttons.length} buttons, shown ${buttons.filter(b => b.shown).length}`);
    if (!buttons.length) { bad('there are no key buttons at all'); return; }
    for (const button of buttons) {
      if (!button.shown) { bad(`the ${button.label} button is not shown in landscape`); continue; }
      // A button too small to hit is the complaint this whole thread started
      // with, and one hanging off the edge of the screen is worse: the first
      // draft of this rail put the left arrow half outside the viewport, which
      // a hit test at its centre did not notice.
      if (button.w < 24 || button.h < 28) bad(`the ${button.label} button is only ${button.w}x${button.h}`);
      if (!button.inside) bad(`the ${button.label} button is not fully on screen (${button.rect})`);
      const want = button.key ? `KEY:${button.key}` : `SYM:0:${SYM_NAME[button.code]}`;
      const has = bindings[button.bind] ?? [];
      if (!has.includes(want)) {
        bad(`${button.label} sends ${want} but DF binds ${button.bind} to ${has.join(', ') || 'nothing'}`);
      } else {
        console.log(`Keys: ${button.label} -> ${want} = DF's ${button.bind}`);
      }
    }

    // The rails must not sit on top of the game, and the game must still be hit.
    const geometry = await page.evaluate(() => {
      const canvas = document.querySelector('#screen canvas').getBoundingClientRect();
      const name = node => node ? (node.id || node.dataset?.bind || node.tagName.toLowerCase()) : null;
      return {canvas: `${Math.round(canvas.left)},${Math.round(canvas.top)} `
                + `${Math.round(canvas.width)}x${Math.round(canvas.height)}`,
              left: Math.round(canvas.left), right: Math.round(innerWidth - canvas.right),
              overGame: name(document.elementFromPoint(canvas.left + canvas.width / 2,
                                                       canvas.top + canvas.height / 2))};
    });
    console.log('Keys: game at', geometry.canvas, 'gap', geometry.left, '/', geometry.right);
    if (geometry.overGame !== 'canvas') bad(`something is over the game: ${geometry.overGame}`);
    for (const button of buttons.filter(b => b.shown)) {
      const over = await page.evaluate(([x, y]) => {
        const hit = document.elementFromPoint(x, y);
        return hit ? (hit.dataset?.bind || hit.id || hit.tagName.toLowerCase()) : null;
      }, [button.x, button.y]);
      if (over !== button.bind) bad(`the ${button.label} button is covered by ${over}`);
    }

    // AND ONE KEY FOR REAL, end to end, with DF as the witness. Escape is the
    // one worth spending the check on: it is the key a soft keyboard cannot
    // produce at all, and the one a player needs to get out of anything.
    for (let tries = 0; tries < 4 && focus() !== 'title/Default'; tries++) dfhack('dfkit/toplevel');
    const canvas = await page.locator('#screen canvas').boundingBox();
    await page.touchscreen.tap(canvas.x + canvas.width * 79.5 / 160,
                               canvas.y + canvas.height * 42.5 / 66);
    await page.waitForTimeout(1800);
    const opened = focus();
    console.log('Keys: tapped into', opened);
    if (opened !== 'title/Settings') { bad(`could not open a screen to escape from (${opened})`); return; }
    await page.locator('#pad button[data-bind=LEAVESCREEN]').tap();
    await page.waitForTimeout(1800);
    const closed = focus();
    console.log('Keys: pressed Back ->', closed);
    if (closed !== 'title/Default') bad(`the Back button did not close the screen (focus ${closed})`);
  } finally { await phone.close(); }
}

async function playWithAThumb(box) {
  const dfhack = argument => execFileSync('docker', ['exec', box, 'sh', '-c',
      `cd /opt/df && ./dfhack-run ${argument} 2>&1`], {encoding:'utf8'})
    .replace(/\x1b\[[0-9;]*m/g, '').split('\n')
    .filter(line => !/_S_create_c_locale/.test(line)).join('\n').trim();
  const focus = () => dfhack(`lua 'print(reqscript("dfkit/gui").focus())'`);
  const dfMouse = () => dfhack(`lua 'print(df.global.gps.mouse_x .. "," .. df.global.gps.mouse_y)'`);
  const toTitle = () => {
    for (let tries = 0; tries < 4; tries++) {
      if (focus() === 'title/Default') return true;
      dfhack('dfkit/toplevel');
      execFileSync('sleep', ['0.5']);
    }
    return false;
  };
  if (!toTitle()) { bad('could not get DF back to the title screen to test touch'); return; }

  const phone = await browser.newContext({viewport:{width:390,height:844},
    hasTouch:true, isMobile:true, deviceScaleFactor:3});
  const page = await phone.newPage();
  try {
    await page.goto(origin);
    if (!process.env.DIRECT_CONTAINER) {
      const token = (await readFile('.dev.vars','utf8')).trim().split('=')[1];
      await page.locator('#token').fill(token);
      await page.getByRole('button',{name:'Enter fortress'}).click();
    }
    await page.waitForSelector('#overlay', {state:'hidden', timeout:180000});
    await page.waitForTimeout(3000);
    const canvas = await page.locator('#screen canvas').boundingBox();
    // DF draws a 160x66 grid, so a cell's middle is a fraction of the canvas.
    const at = (cx, cy) => ({x: canvas.x + canvas.width * (cx + 0.5) / 160,
                             y: canvas.y + canvas.height * (cy + 0.5) / 66});
    console.log(`Phone: canvas ${Math.round(canvas.width)}x${Math.round(canvas.height)},`
      + ` one DF row = ${(canvas.height/66).toFixed(2)}px`);

    // ONE: A TAP HAS TO ARRIVE AS A CLICK.
    //
    // DF reads the mouse button once a frame and noVNC synthesises a tap as a
    // press and a release with nothing between them, so before app.js held the
    // release back, every tap on a phone aimed perfectly and did nothing --
    // 0 out of 5 at a 0ms hold against 5 out of 5 at 15ms. There is no way to
    // see this from the page: the click is sent, the cursor moves, and the game
    // simply does not act. Only DF can say.
    const settings = at(79, 42);
    await page.touchscreen.tap(settings.x, settings.y);
    await page.waitForTimeout(1800);
    const landed = focus();
    console.log('Phone: tapped Settings ->', landed, 'cursor', dfMouse());
    if (landed !== 'title/Settings') bad(`a tap did not activate a control (focus ${landed})`);
    toTitle();

    // TWO: TWO TAPS IN A ROW HAVE TO GO WHERE THEY WERE AIMED.
    //
    // noVNC pulls a second tap onto the first tap's spot when they are within
    // 50 page pixels and a second of each other, so a double-tap reads as a
    // double-click. Scaled to a handset those 50 pixels are ~14 rows of the
    // game, so tapping down a menu put every click on the top entry.
    const first = at(8, 10), second = at(8, 20);
    await page.touchscreen.tap(first.x, first.y);
    await page.waitForTimeout(300);
    await page.touchscreen.tap(second.x, second.y);
    await page.waitForTimeout(900);
    const where = dfMouse();
    console.log('Phone: tapped 8,10 then 8,20 300ms later -> cursor', where);
    if (where !== '8,20') bad(`the second tap was dragged back to the first (cursor ${where})`);

    // AND THE SNAP STILL DOES ITS JOB: a real double-tap is two taps on one
    // spot, and both must still land on the same pixel.
    toTitle();
    const near = at(8, 12);
    await page.touchscreen.tap(first.x, first.y);
    await page.waitForTimeout(300);
    await page.touchscreen.tap(near.x, near.y);
    await page.waitForTimeout(900);
    const together = dfMouse();
    console.log('Phone: a genuine double-tap still lands twice on one spot ->', together);
    if (together !== '8,10') bad(`double-tap no longer snaps to one spot (cursor ${together})`);

    // The game must not be something the page can scroll away under a thumb.
    const touchAction = await page.evaluate(() =>
      getComputedStyle(document.querySelector('#screen canvas')).touchAction);
    console.log('Phone: touch-action on the game is', touchAction);
    if (touchAction !== 'none') bad('the browser can still treat a touch on the game as a page gesture');
    toTitle();
  } finally { await phone.close(); }
}
if (failed) process.exitCode = 1;
console.log(failed ? 'SMOKE FAILED' : 'SMOKE PASSED');
