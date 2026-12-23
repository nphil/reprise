// Serves web/dist and a pretend Reprise, for looking at the pages without the real thing. Node only.
//   MOCK_DATA=<folder> node mock/server.mjs [port] [address]
// The folder holds library.json and pics/. Nothing is ever sent anywhere; a restart forgets every change.
import { readFileSync, readdirSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import http from 'node:http';
import { extname, join, normalize } from 'node:path';
import { pathToFileURL } from 'node:url';

const DIST = new URL('../dist/', import.meta.url).pathname;
const CSP = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'";
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.woff2': 'font/woff2' };

export function start(port = 0, address = '127.0.0.1', data = process.env.MOCK_DATA) {
  const library = JSON.parse(readFileSync(join(data, 'library.json'), 'utf8'));
  const files = new Set(readdirSync(join(data, 'pics')));
  const pic = (name) => `/pics/${name}`;
  const short = (id) => id.slice(0, 12);
  const has = (id) => files.has(`${short(id)}-still.jpg`);
  const posterOf = (show) => pic(`poster-${short(library.shows[show]?.[0] ?? '')}.jpg`);
  const episodes = new Map();
  for (const [key, list] of Object.entries(library.seasons)) {
    const [show, season] = key.split('|');
    for (const e of list)
      episodes.set(e.id, {
        id: e.id, show, season: Number(season), episode: e.episode, title: e.title ?? '', duration_ms: e.duration_ms, poster: posterOf(show),
        still: has(e.id) ? pic(`${short(e.id)}-still.jpg`) : posterOf(show), revision: 1,
        skips: e.markers.filter((m) => m.kind === 'intro' || m.kind === 'credits').map((m) => ({ kind: m.kind, start_ms: m.start_ms, end_ms: m.end_ms, set_by: 'reprise', state: 'in_plex' })).sort((a, b) => a.start_ms - b.start_ms),
      });
  }
  const { watched, question } = library;
  for (const [id, kind] of question) episodes.get(id).skips.find((s) => s.kind === kind).state = 'question';
  const undos = new Map();
  let first = new Set(library.first);
  let settings = library.settings;
  const done = library.done.map((d, i) => ({ id: `d${i}`, at: '', undone: false, ...d }));
  const card = ({ revision, ...e }) => e;

  const answer = (e, kind, skip) => {
    const key = `u${undos.size + 1}`;
    undos.set(key, { e, kind, old: e.skips.find((s) => s.kind === kind) ?? null });
    e.skips = [...e.skips.filter((s) => s.kind !== kind), ...(skip ? [skip] : [])].sort((a, b) => a.start_ms - b.start_ms);
    return { state: 'in_plex', message: skip ? 'Saved. Plex skips it now.' : 'Saved. Plex does not skip here now.', skip: skip && { kind, start_ms: skip.start_ms, end_ms: skip.end_ms }, revision: ++e.revision, undo: key };
  };
  const sheet = (id, at, tag) => {
    const name = [...files].filter((f) => f.startsWith(`${short(id)}-`) && f.includes(`-${tag}-`)).sort((a, b) => Math.abs(a.split('-')[1] - at) - Math.abs(b.split('-')[1] - at))[0];
    if (!name) return { url: '', columns: 1, ratio: 16 / 9, dark: [], times: [] };
    const from = Number(name.split('-')[3].slice(0, -4));
    return { url: pic(name), columns: 24, ratio: 16 / 9, dark: library.dark[name], times: Array.from({ length: 24 }, (_, i) => from + i * (tag === 'f' ? 250 : 2500)) };
  };

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://x');
    const path = decodeURIComponent(url.pathname);
    const send = (status, body, type = 'application/json') => {
      res.writeHead(status, { 'content-type': type, 'content-security-policy': CSP, 'cache-control': path.startsWith('/pics/') ? 'max-age=3600' : 'no-store' });
      res.end(body);
    };
    const json = (value, status = 200) => send(status, JSON.stringify(value));
    const no = (status, message) => json({ error: 'mock', message }, status);
    const file = async (root, name) => {
      try {
        send(200, await readFile(join(root, normalize(name).replace(/^(\.\.[/\\])+/, ''))), TYPES[extname(name)] ?? 'application/octet-stream');
      } catch {
        send(404, '', 'text/plain');
      }
    };
    let text = '';
    for await (const chunk of req) text += chunk;
    const body = text ? JSON.parse(text) : {};
    if (!path.startsWith('/api/')) {
      if (path.startsWith('/pics/')) return file(data, path);
      if (path.startsWith('/sample')) return file(data, extname(path) ? path : 'sample.html');
      return file(DIST, extname(path) ? path : 'index.html');
    }
    if (req.method !== 'GET') await new Promise((r) => setTimeout(r, 350));

    if (path === '/api/app/home') {
      const [last, ...before] = watched.map(([id, when]) => ({ ...card(episodes.get(id)), when }));
      const questions = [...episodes.values()].flatMap((e) => e.skips.filter((s) => s.state === 'question').map((s) => ({ episode: card(e), kind: s.kind })));
      return json({ status: { bad: false, text: 'All is well', to: null }, watching: false, last, before, questions });
    }
    if (path === '/api/app/library')
      return json(Object.keys(library.shows).map((name) => {
        const own = [...episodes.values()].filter((e) => e.show === name);
        const n = own.length || library.counts[name] || 12;
        return { name, poster: posterOf(name), episodes: n, skips: own.length ? own.filter((e) => e.skips.length).length : n, questions: own.reduce((c, e) => c + e.skips.filter((s) => s.state === 'question').length, 0), first: first.has(name) };
      }).sort((a, b) => a.name.localeCompare(b.name)));
    if (path === '/api/app/show') {
      const name = url.searchParams.get('name');
      const own = [...episodes.values()].filter((e) => e.show === name);
      if (!own.length) return no(404, 'This show is only a picture in the sample.');
      return json({ name, poster: posterOf(name), first: first.has(name), seasons: [...new Set(own.map((e) => e.season))].map((number) => ({ number, episodes: own.filter((e) => e.season === number).map(card) })) });
    }
    if (path === '/api/app/first') {
      first = new Set(body.on ? [...first, body.name] : [...first].filter((n) => n !== body.name));
      return json({});
    }
    if (path === '/api/reprise/skips' && req.method === 'GET') {
      const e = episodes.get(url.searchParams.get('media_version_id'));
      return e ? json({ episode: card(e), revision: e.revision, skips: e.skips }) : no(404, 'This episode is not in Reprise.');
    }
    if (path === '/api/reprise/skips') {
      const e = episodes.get(body.media_version_id);
      if (body.expected_revision !== undefined && body.expected_revision !== e.revision) return no(409, 'This changed in the meantime. Open it again.');
      return json(answer(e, body.kind, body.none ? null : { kind: body.kind, start_ms: body.start_ms, end_ms: body.end_ms, set_by: 'you', state: 'in_plex' }));
    }
    if (path === '/api/reprise/skips/undo') {
      const u = undos.get(body.undo);
      return json({ ...answer(u.e, u.kind, u.old), message: 'Undone. Plex has the old one again.' });
    }
    if (path.startsWith('/api/app/edges/')) {
      const id = path.slice(15);
      const ends = [Number(url.searchParams.get('start_ms')), Number(url.searchParams.get('end_ms'))];
      return json({ near: ends.map((t) => sheet(id, t, 'f')), far: ends.map((t) => sheet(id, t, 'c')), cuts: ends.map((t) => (library.cuts[id] ?? []).filter((c) => Math.abs(c - t) < 14000)) });
    }
    if (path === '/api/app/activity') {
      const days = [...new Set(done.map((d) => d.day))].map((day) => ({ day, items: done.filter((d) => d.day === day).map((d) => ({ ...d, episode: card(episodes.get(d.episode)) })) }));
      return json({ now: library.now, days });
    }
    if (path === '/api/app/undo') {
      for (const d of done) if (body.ids.includes(d.id)) d.undone = true;
      return json({});
    }
    if (path === '/api/app/settings') return json(req.method === 'PATCH' ? (settings = { ...settings, ...body }) : settings);
    if (path === '/api/reprise/alerts/test') return json({});
    return no(404, 'Not in the sample.');
  });
  return new Promise((resolve) => server.listen(port, address, () => resolve({ port: server.address().port, close: () => server.close() })));
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { port } = await start(Number(process.argv[2] ?? 4179), process.argv[3]);
  console.log(`http://127.0.0.1:${port}`);
}
