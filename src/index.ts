import { PWA_ASSETS } from './pwa-assets';
import { Container } from '@cloudflare/containers';
export { ContainerProxy } from '@cloudflare/containers';

// Idle periods to hold a container whose disk has progress R2 lacks. At the
// 5m sleepAfter below this is roughly an hour for a retry or a person to land.
const HOLD_LIMIT = 12;

// The agent's key never reaches the container at all. It stays in the Worker,
// which attaches it on the way out -- see the outbound handler below. Declared
// here rather than waiting for `npm run types` to notice it, so a checkout
// without it in .dev.vars still typechecks.
// Both shapes of it: the Worker's handlers are typed against the global `Env`
// and the outbound handlers against `Cloudflare.Env`, and wrangler generates
// the two separately.
declare global {
  interface Env { OPENROUTER_API_KEY?: string }
  namespace Cloudflare { interface Env { OPENROUTER_API_KEY?: string } }
}

// What the container gets instead of a key. It has to be a non-empty
// key-shaped string, because the agent runtime will not send an Authorization
// header at all without one, and the Worker can only replace a header that
// exists. Anyone who reads it out of the container has read nothing.
const KEY_STANDS_HERE = 'sk-worker-attaches-the-real-key';

export class Fortress extends Container<Env> {
  defaultPort = 8080;
  sleepAfter = '5m';
  // Still no internet. The agent reaches OpenRouter through the outbound
  // handler below and can reach nothing else -- see the note there.
  enableInternet = false;
  override envVars = {
    // A placeholder when a key exists, and an empty string when one does not.
    // The empty case matters: the container reports at startup that turns will
    // refuse to run, and that stays true and visible now that it cannot tell
    // whether a key exists by looking at one.
    OPENROUTER_API_KEY: this.env.OPENROUTER_API_KEY ? KEY_STANDS_HERE : '',
    OPENROUTER_BASE_URL: 'http://openrouter.internal/api/v1',
    DIAGNOSTICS_URL: 'http://diagnostics.internal',
  };

  override async fetch(request: Request): Promise<Response> {
    // The screen lock is the agent's, and the container's own check for it is
    // "did this come from loopback?" -- which is a guess about where Cloudflare's
    // proxy sits in the network namespace, not a fact I can verify from here. If
    // that proxy dials 127.0.0.1, the container's check is vacuous and a signed-in
    // browser could drop the lock mid-turn, handing itself a keyboard while the
    // agent is halfway through a menu. Refusing here does not depend on the
    // networking: nothing outside the container reaches these two routes at all.
    // The browser reads the lock from /api/status, which stays open.
    if (new URL(request.url).pathname.startsWith('/api/screen/')) {
      return new Response('The screen lock is held from inside the container.', { status: 403 });
    }
    if (new URL(request.url).pathname === '/websockify') {
      await this.startAndWaitForPorts();
      // Focus the SDL window on reconnect as well as first launch. This also
      // works for an already-running container, without replacing its process.
      const process = await this.ctx.container!.exec(['python3', '-c', `
import ctypes, re, subprocess, time
for _ in range(100):
    tree = subprocess.check_output(['xwininfo', '-display', ':99', '-root', '-tree'])
    match = re.search(rb'(0x[0-9a-f]+) "Dwarf Fortress"', tree)
    if match:
        x = ctypes.CDLL('libX11.so.6')
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        display = x.XOpenDisplay(b':99')
        if not display: raise RuntimeError('No display')
        x.XSetInputFocus(display, int(match[1], 16), 2, 0)
        x.XCloseDisplay(display)
        break
    time.sleep(0.1)
`]);
      const result = await process.output();
      if (result.exitCode !== 0) throw new Error('Unable to focus the DF display');
    }
    return super.fetch(request);
  }

  override async onActivityExpired() {
    // Probing a stopped container would boot it again, so the container we are
    // trying to let sleep must never be revived by this check.
    if (!this.ctx.container?.running) return;
    const response = await this.containerFetch('http://localhost/api/status');
    const status = await response.json<{ phase: string; safeToStop: boolean; holdingUnsavedWork: boolean }>();
    if (status.safeToStop) {
      await this.ctx.storage.delete('holdRenewals');
      return this.stop();
    }
    // Restoring, saving, backing up or being played: real work is in flight.
    if (!status.holdingUnsavedWork) return this.renewActivityTimeout();
    // Disk holds progress R2 lacks and only a person can resolve it. Hold the
    // container, but bounded: an unbounded hold is an unbounded bill for data
    // nobody may ever collect. Counted in storage so an eviction cannot silently
    // restart the window and turn the bound into a permanent hold.
    const renewals = (await this.ctx.storage.get<number>('holdRenewals') ?? 0) + 1;
    await this.ctx.storage.put('holdRenewals', renewals);
    if (renewals < HOLD_LIMIT) return this.renewActivityTimeout();
    console.error(`Stopping in phase ${status.phase} after ${renewals} idle periods holding unsaved work`);
    await this.stop();
  }
}

// Private virtual hosts, reachable only by this container through Cloudflare's
// outbound interception. No R2 credentials or public upload endpoint required.
Fortress.outboundByHost = {
  // The agent's only way off the machine.
  //
  // `enableInternet` is false, so the container cannot dial openrouter.ai (or
  // anything else) itself. Plain HTTP to this made-up host is the one shape with
  // a working precedent here -- it is what saves.internal already does -- and it
  // sidesteps the question of whether an intercepted TLS session could be
  // terminated at all without shipping a CA into the image.
  //
  // The allowlist is the point. Everything the container can reach is on these
  // two lines, so an agent with a shell has no route to anywhere else.
  //
  // The two lines are what pi was OBSERVED to need, not a guess: pointing
  // OPENROUTER_BASE_URL at a local server that logs and 401s, a turn makes
  // exactly one request -- POST /api/v1/chat/completions -- and no others.
  // /models is here because `--offline` is what suppresses the startup calls,
  // and a future turn without it should degrade to a listing rather than a 403.
  'openrouter.internal': async (request, env) => {
    const url = new URL(request.url);
    const chat = request.method === 'POST' && url.pathname === '/api/v1/chat/completions';
    const models = request.method === 'GET' && url.pathname === '/api/v1/models';
    if (!chat && !models) return new Response('Not a permitted model request', { status: 403 });
    // THE KEY LIVES HERE AND NOWHERE ELSE.
    //
    // Being the only route out is what makes this possible: whatever the
    // container sent is discarded and the real credential is attached here, so
    // the container holds a placeholder and an agent that reads it -- which it
    // can, `dfhack-run lua` is code execution as the game's own user -- has
    // read nothing. This is the one move that actually closes the gap that
    // ownership and uid separation only narrow. See EXECUTIVE-CORE.md 10.5.
    if (!env.OPENROUTER_API_KEY) {
      return new Response('No model key is configured for this fortress', { status: 503 });
    }
    const headers = new Headers(request.headers);
    headers.set('authorization', `Bearer ${env.OPENROUTER_API_KEY}`);
    // Rebuilt field by field rather than `new Request(url, request)`, whose
    // headers are not reliably mutable, and returned directly so the response
    // body streams rather than being buffered here.
    return fetch(`https://openrouter.ai${url.pathname}${url.search}`, {
      method: request.method,
      headers,
      body: request.body,
    });
  },
  'saves.internal': async (request, env, ctx) => {
    const path = new URL(request.url).pathname;
    if (!/^\/(latest\.json|snapshots\/[a-f0-9-]{36}\/(manifest\.json|part-\d{5}))$/.test(path)) {
      return new Response('Invalid save key', { status: 400 });
    }
    const key = `classic-53.16/${ctx.containerId}${path}`;
    if (request.method === 'GET') {
      const object = await env.SAVES.get(key);
      return new Response(object?.body ?? null, { status: object ? 200 : 404 });
    }
    if (request.method === 'PUT') {
      const size = Number(request.headers.get('content-length'));
      if (!Number.isSafeInteger(size) || size <= 0 || size > 16 * 1024 * 1024) {
        return new Response('Invalid chunk size', { status: 413 });
      }
      await env.SAVES.put(key, request.body, {
        httpMetadata: { contentType: path.endsWith('.json') ? 'application/json' : 'application/octet-stream' },
      });
      return new Response(null, { status: 204 });
    }
    return new Response('Method not allowed', { status: 405 });
  },
  'diagnostics.internal': async (request, env, ctx) => {
    const path = new URL(request.url).pathname;
    if (request.method !== 'PUT') return new Response('Method not allowed', { status: 405 });
    if (!/^\/(agent|crashes)\/\d{8}T\d{6}\.\d{6}Z-[a-f0-9]{32}\.json$/.test(path)) {
      return new Response('Invalid diagnostic key', { status: 400 });
    }
    const size = Number(request.headers.get('content-length'));
    if (!Number.isSafeInteger(size) || size <= 0 || size > 1024 * 1024) {
      return new Response('Invalid diagnostic size', { status: 413 });
    }
    await env.SAVES.put(`diagnostics/${ctx.containerId}${path}`, request.body, {
      httpMetadata: { contentType: 'application/json' },
    });
    return new Response(null, { status: 204 });
  },
};

function escapeHtml(value: string) {
  return value.replace(/[&<>"']/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]!);
}

async function diagnosticsRoute(request: Request, env: Env, url: URL) {
  const prefix = 'diagnostics/';
  if (url.pathname === '/diagnostics' || url.pathname === '/diagnostics/') {
    const objects: R2Object[] = [];
    let cursor: string | undefined;
    do {
      const page = await env.SAVES.list({ prefix, cursor, limit: 1000 });
      objects.push(...page.objects);
      cursor = page.truncated ? page.cursor : undefined;
    } while (cursor);
    objects.sort((a, b) => b.uploaded.getTime() - a.uploaded.getTime());
    const rows = objects.map(object => {
      const path = object.key.slice(prefix.length);
      const href = path.split('/').map(encodeURIComponent).join('/');
      return `<li><a href="/diagnostics/${href}">${escapeHtml(path)}</a> <small>${escapeHtml(object.uploaded.toISOString())} · ${object.size} bytes</small></li>`;
    }).join('');
    return new Response(`<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Fortress diagnostics</title><style>body{font:16px system-ui;max-width:1000px;margin:40px auto;padding:0 20px;background:#111916;color:#ecdfbb}a{color:#e5bd6a}li{margin:.7em 0}small{color:#a3b0a5}</style><h1>Fortress diagnostics</h1><p>${objects.length} stored report${objects.length === 1 ? '' : 's'}</p><ol>${rows}</ol></html>`, { headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' } });
  }
  const encoded = url.pathname.slice('/diagnostics/'.length);
  let path: string;
  try { path = decodeURIComponent(encoded); } catch { return new Response('Invalid diagnostic key', { status: 400 }); }
  if (!/^[^/]+\/(agent|crashes)\/\d{8}T\d{6}\.\d{6}Z-[a-f0-9]{32}\.json$/.test(path)) {
    return new Response('Invalid diagnostic key', { status: 400 });
  }
  const object = await env.SAVES.get(prefix + path);
  if (!object) return new Response('Diagnostic not found', { status: 404 });
  return new Response(object.body, { headers: {
    'content-type': object.httpMetadata?.contentType || 'application/json',
    'content-disposition': `inline; filename="${path.split('/').at(-1)}"`,
    'cache-control': 'no-store',
  } });
}

const loginPage = `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Cloud Fortress · Sign in</title><style>body{background:#111916;color:#ecdfbb;font:18px system-ui;max-width:420px;margin:15vh auto;padding:24px}input,button{box-sizing:border-box;width:100%;padding:14px;margin-top:16px;font:inherit}button{background:#c5a561;border:0;cursor:pointer}p{color:#a3b0a5}</style><h1>Cloud Fortress</h1><p>Your fortress, anywhere.</p><form method="post" action="/login"><label for="token">Access key</label><input id="token" name="token" type="password" required autocomplete="current-password"><button>Enter fortress</button></form></html>`;

async function digest(value: string): Promise<ArrayBuffer> {
  return crypto.subtle.digest('SHA-256', new TextEncoder().encode(value));
}
async function equal(a: string, b: string) {
  return crypto.subtle.timingSafeEqual(await digest(a), await digest(b));
}
async function signature(expires: string, secret: string) {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const bytes = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(expires));
  return Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('');
}

export default {
  async fetch(request, env): Promise<Response> {
    const secret = env.ACCESS_TOKEN;
    if (!secret) return new Response('Access key is not configured.', { status: 503 });
    const url = new URL(request.url);
    if (request.method !== 'GET' && request.method !== 'HEAD' || request.headers.get('upgrade')?.toLowerCase() === 'websocket') {
      if (request.headers.get('origin') !== url.origin) return new Response('Invalid origin', { status: 403 });
    }
    if (url.pathname === '/login') {
      if (request.method === 'GET') return new Response(loginPage, { headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' } });
      if (request.method !== 'POST') return new Response(null, { status: 405 });
      if (Number(request.headers.get('content-length') || 0) > 4096) return new Response(null, { status: 413 });
      const form = new URLSearchParams(await request.text());
      if (!await equal(form.get('token') ?? '', secret)) return new Response('Incorrect access key.', { status: 401 });
      const expires = String(Date.now() + 7 * 86400_000);
      return new Response(null, { status: 303, headers: {
        location: '/', 'cache-control': 'no-store',
        'set-cookie': `fortress=${expires}.${await signature(expires, secret)}; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=604800`,
      } });
    }
    // THE MANIFEST AND ITS ICONS ARE FETCHED WITHOUT THE COOKIE.
    //
    // Not a choice the page makes: a browser fetches a same-origin manifest,
    // and every icon named in it, with credentials omitted. Behind the session
    // check those requests get a redirect to /login, the manifest never parses,
    // and the page is simply not installable -- with nothing in the browser to
    // say why. So these few paths answer to anyone. They are a name, two
    // colours and a sun; there is no fortress in them.
    //
    // THE WORKER HOLDS THE BYTES ITSELF, and that is the part that matters.
    // Forwarding them to the container is the obvious implementation and it
    // opens a door: the forward goes through the Durable Object, and a DO fetch
    // STARTS THE CONTAINER. Anyone who found the hostname could boot a fortress
    // -- and hold one awake against `sleepAfter` -- by polling an icon, without
    // ever signing in. Served from here, an unauthenticated request cannot
    // reach the DO at all, which is the same rule as before this block existed.
    // src/pwa-assets.ts is generated by scripts/make-pwa.mjs from the very
    // files container/assets/ serves; check-pwa-sync.mjs fails if they drift.
    const pwa = request.method === 'GET' ? PWA_ASSETS[url.pathname] : undefined;
    if (pwa) {
      const body = pwa.binary
        ? Uint8Array.from(atob(pwa.body), c => c.charCodeAt(0))
        : pwa.body;
      return new Response(body, { headers: {
        'content-type': pwa.type,
        // Same bargain as /assets/: the page and its icons redeploy together,
        // so a phone must never install today's manifest against last week's.
        'cache-control': 'no-cache',
      } });
    }
    const cookie = request.headers.get('cookie')?.match(/(?:^|;\s*)fortress=(\d+)\.([a-f0-9]{64})(?:;|$)/);
    if (!cookie || Number(cookie[1]) < Date.now() || !await equal(cookie[2], await signature(cookie[1], secret))) {
      if (url.pathname.startsWith('/api/') || url.pathname === '/websockify') return new Response('Sign in required', { status: 401 });
      return Response.redirect(`${url.origin}/login`, 303);
    }
    if (request.method === 'GET' && url.pathname.startsWith('/diagnostics')) {
      return diagnosticsRoute(request, env, url);
    }
    try {
      return await env.FORTRESS.getByName('private-fortress').fetch(request);
    } catch (error) {
      console.error('Container request failed', error);
      return new Response('Fortress is starting or unavailable. Please retry shortly.', { status: 503 });
    }
  },
} satisfies ExportedHandler<Env>;
