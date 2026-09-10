// The Worker's copy of the PWA assets is still the container's copy.
//
// src/pwa-assets.ts exists because an unauthenticated request must never reach
// the Durable Object (see the comment at its use site in src/index.ts). The
// cost of that is two copies of the same five files, and the failure it invites
// is silent: change the icon, forget to re-run scripts/make-pwa.mjs, and phones
// install one mark while the page shows another -- with everything green.
//
// So this compares bytes, not timestamps and not a "generated" marker. A hash
// that matches is a claim about the files themselves.
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { PWA_ASSETS } from '../src/pwa-assets.ts';

const SOURCE = {
  '/manifest.webmanifest': 'container/assets/manifest.webmanifest',
  '/assets/icon.svg': 'container/assets/icon.svg',
  '/assets/icon-192.png': 'container/assets/icon-192.png',
  '/assets/icon-512.png': 'container/assets/icon-512.png',
  '/assets/apple-touch-icon.png': 'container/assets/apple-touch-icon.png',
};

let bad = 0;
const fail = m => { console.error(`FAIL: ${m}`); bad++; };

// Every route the Worker answers is one we meant to answer, and no route the
// page needs is missing. A one-sided check would pass on a half-run generator.
for (const route of Object.keys(PWA_ASSETS)) {
  if (!SOURCE[route]) fail(`the Worker serves ${route}, which has no source file`);
}
for (const [route, path] of Object.entries(SOURCE)) {
  const held = PWA_ASSETS[route];
  if (!held) { fail(`${route} is not in src/pwa-assets.ts`); continue; }
  const raw = await readFile(path);
  const sha = createHash('sha256').update(raw).digest('hex');
  if (sha !== held.sha256) {
    fail(`${route} differs from ${path} -- re-run scripts/make-pwa.mjs`);
    continue;
  }
  // The recorded hash could itself be stale relative to the body next to it,
  // so decode what the Worker would actually send and hash THAT too.
  const sent = held.binary ? Buffer.from(held.body, 'base64') : Buffer.from(held.body, 'utf8');
  if (createHash('sha256').update(sent).digest('hex') !== sha) {
    fail(`${route}: the stored body does not match its own recorded hash`);
    continue;
  }
  console.log(`${route} matches ${path} (${sent.length} bytes, ${held.type})`);
}

// The manifest names icons; the Worker must be able to serve every one of them,
// or an install fails on a path this check never thought to list.
const manifest = JSON.parse(PWA_ASSETS['/manifest.webmanifest'].body);
for (const icon of manifest.icons) {
  if (!PWA_ASSETS[icon.src]) fail(`the manifest names ${icon.src}, which the Worker does not serve`);
}

console.log(bad ? 'PWA ASSETS OUT OF SYNC' : 'PWA assets in sync');
process.exit(bad ? 1 : 0);
