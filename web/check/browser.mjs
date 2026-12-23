// A small Chromium driver with no dependencies: serves the built pages through web/mock and speaks the DevTools protocol.
import { spawn } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** `APP=http://...` looks at a running Reprise instead of the pretend one. */
export async function start() {
  const server = process.env.APP ? null : await (await import('../mock/server.mjs')).start();
  const origin = process.env.APP ?? `http://127.0.0.1:${server.port}`;
  const profile = await mkdtemp(join(tmpdir(), 'check-'));
  const chrome = spawn(process.env.CHROME ?? 'chromium', ['--headless=new', '--no-sandbox', '--disable-gpu', '--no-proxy-server', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'], env: { ...process.env, HOME: profile, XDG_CONFIG_HOME: profile, XDG_CACHE_HOME: profile } });
  const endpoint = await new Promise((ok, fail) => {
    let log = '';
    chrome.stderr.on('data', (d) => { log += d; const m = log.match(/ws:\/\/\S+/); if (m) ok(m[0]); });
    setTimeout(() => fail(new Error(`Chromium did not start: ${log.slice(-300)}`)), 120000).unref();
  });
  const pages = await (await fetch(`${endpoint.replace('ws:', 'http:').replace(/\/devtools.*/, '')}/json`)).json();
  const ws = new WebSocket(pages.find((p) => p.type === 'page').webSocketDebuggerUrl);
  await new Promise((r) => { ws.onopen = r; });
  let id = 0;
  const waiting = new Map();
  const listeners = new Map();
  const errors = [];
  ws.onmessage = ({ data }) => {
    const m = JSON.parse(data);
    if (m.id) { waiting.get(m.id)?.(m.result ?? m); waiting.delete(m.id); return; }
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description ?? m.params.exceptionDetails.text);
    listeners.get(m.method)?.(m.params);
  };
  const send = (method, params = {}) => new Promise((r) => { waiting.set(++id, r); ws.send(JSON.stringify({ id, method, params })); });
  const js = async (expression) => (await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })).result?.value;
  await send('Page.enable'); await send('Runtime.enable'); await send('Network.enable');
  const until = async (expression, what) => {
    for (let i = 0; i < 1200; i++) { await sleep(25); if (await js(expression)) return; }
    throw new Error(`Page did not open: ${what} ${errors.at(-1) ?? ''}`);
  };
  return {
    origin, send, js, errors, until, on: (method, fn) => listeners.set(method, fn),
    async size(width, height, scale = 1, touch = false) {
      await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: scale, mobile: touch });
      await send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: 5 });
    },
    /** A screen: its address, the theme, and what to tap once it is there. */
    async open(path, { theme = 'lucent-dark', then, wait = 500 } = {}) {
      await send('Page.navigate', { url: 'about:blank' });
      await send('Page.navigate', { url: `${origin}${path}${path.includes('?') ? '&' : '?'}theme=${theme}` });
      const idle = `document.readyState === 'complete' && !!document.querySelector('main')?.innerText.trim() && !document.querySelector('[aria-busy=true]') && [...document.images].every((i) => i.complete || i.loading === 'lazy')`;
      await until(`location.href !== 'about:blank' && ${idle}`, path);
      if (then) { await js(then); await sleep(wait); await until(idle, path); }
    },
    async picture(full = false) { return Buffer.from((await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: full })).data, 'base64'); },
    async stop() { ws.close(); server?.close(); chrome.kill(); await sleep(200); await rm(profile, { recursive: true, force: true }).catch(() => {}); },
  };
}
