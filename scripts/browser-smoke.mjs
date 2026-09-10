import { chromium } from '@playwright/test';
import { readFile } from 'node:fs/promises';
const origin = process.env.TEST_ORIGIN || 'http://localhost:8787';
const browser = await chromium.launch({executablePath:'/sbin/chromium',headless:true,args:['--no-sandbox']});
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
  console.log('Browser stream connected; screenshot: /tmp/fortress-browser.png');
} finally { await browser.close(); }
