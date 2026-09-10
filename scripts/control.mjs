import { chromium } from '@playwright/test';
import { readFile } from 'node:fs/promises';
const origin=process.env.TEST_ORIGIN || 'http://localhost:8080';
const browser=await chromium.launch({executablePath:'/sbin/chromium',headless:true,args:['--no-sandbox']});
try {
 const page=await browser.newPage({viewport:{width:1440,height:1100}});
 await page.goto(origin);
 if (await page.locator('#token').count()) {
  await page.locator('#token').fill((await readFile('.dev.vars','utf8')).trim().split('=')[1]);
  await page.getByRole('button',{name:'Enter fortress'}).click();
 }
 await page.waitForSelector('#overlay',{state:'hidden',timeout:180000});
 await page.waitForTimeout(1000);
 for (const action of JSON.parse(process.argv[2] || '[]')) {
  if(action.click) await page.mouse.click(...action.click, {delay:150});
  if(action.key) await page.keyboard.press(action.key, {delay:150});
  await page.waitForTimeout(action.wait || 1000);
 }
 await page.screenshot({path:'/tmp/fortress-control.png'});
 console.log(await page.evaluate(async()=>(await fetch('/api/status')).json()));
}finally{await browser.close();}
