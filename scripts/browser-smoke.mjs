import { chromium } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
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

  // THE TAB SPLIT'S ONE REAL HAZARD.
  //
  // noVNC scales its canvas from the container's size through an observer this
  // page registers no handler for. A pane hidden with `display:none` has zero
  // dimensions, so if the observer does not fire on the way back, the game
  // returns mis-sized -- and nothing else in this repo would notice. The page
  // hides the pane with `visibility` for exactly that reason; this is the check
  // that says the reason still holds.
  const before = await page.locator('#screen canvas').boundingBox();
  await page.locator('#tab-agent').click();
  await page.waitForSelector('#agent', {state:'visible'});
  const hidden = await page.locator('#screen canvas').boundingBox();
  await page.waitForTimeout(700);
  await page.locator('#tab-fortress').click();
  await page.waitForTimeout(1200);
  const after = await page.locator('#screen canvas').boundingBox();
  const same = (a, b) => Math.abs(a.width - b.width) < 2 && Math.abs(a.height - b.height) < 2;
  console.log(`Canvas ${Math.round(before.width)}x${Math.round(before.height)}`
    + ` -> agent tab ${Math.round(hidden.width)}x${Math.round(hidden.height)}`
    + ` -> back ${Math.round(after.width)}x${Math.round(after.height)}`);
  if (!same(before, hidden)) bad('the screen lost its box on the agent tab');
  if (!same(before, after)) bad('the screen did not come back the same size');

  // The socket must survive a tab switch: viewers dropping to zero starts the
  // park countdown under a player who is still sitting there.
  const viewers = (await page.evaluate(async () => (await fetch('/api/status')).json())).viewers;
  console.log('Viewers after switching tabs and back:', viewers);
  if (viewers < 1) bad('the tab switch dropped the screen connection');

  // And the pane itself does something.
  await page.locator('#tab-agent').click();
  await page.waitForSelector('#instruction', {state:'visible'});
  await page.screenshot({path:'/tmp/fortress-agent-tab.png'});
  console.log('Agent tab note:', (await page.locator('#ask-note').textContent()).trim());
  console.log('Send enabled:', !(await page.locator('#send').isDisabled()));

  // SMOKE_TURN=1 sends a real instruction through the pane. Off by default and
  // deliberately: against a deployed service this hands someone's fortress to
  // the agent. Run it against a container started with PLAY_BIN=/bin/echo.
  if (process.env.SMOKE_TURN === '1') {
    await page.locator('#instruction').fill('dig us a dining hall');
    await page.locator('#send').click();
    const row = page.locator('#turns li').first();
    await row.waitFor({timeout:30000});
    await page.waitForFunction(
      () => document.querySelector('.turn-state')?.textContent !== 'running', null, {timeout:60000});
    console.log('Turn row:', (await row.locator('.turn-head').textContent()).replace(/\s+/g,' ').trim());
    // Sending opens the new turn's log on its own -- the point of the pane is
    // watching the turn, not hunting for it -- so this asserts rather than clicks.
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
} finally { await browser.close(); }
if (failed) process.exitCode = 1;
console.log(failed ? 'SMOKE FAILED' : 'SMOKE PASSED');
