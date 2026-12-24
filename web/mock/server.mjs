// Serves web/dist and a pretend Reprise with a library that does not exist, for looking at the pages without the real
// thing. Node only.   node mock/server.mjs [port] [address]
// Nothing is ever sent anywhere; a restart forgets every change. `?as=` picks a situation, see SITUATIONS.
import { readFile } from 'node:fs/promises';
import http from 'node:http';
import { extname, join, normalize } from 'node:path';
import { pathToFileURL } from 'node:url';
import { dice, edge, frame, poster, still } from './art.mjs';

const DIST = new URL('../dist/', import.meta.url).pathname;
const CSP = "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; media-src 'self' blob:; frame-ancestors 'self'; base-uri 'none'; form-action 'self'";
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.webmanifest': 'application/manifest+json' };
const SHOWS = ['Harbour Lights', 'The Long Orbit', 'Paper Foxes', 'Night Bus to Marrow', 'Saltwater Kings', 'Quiet Machines', "The Mapmaker's Daughter", 'Low Tide', 'Ember Street', 'Glass Meridian', 'Tin Comet', 'Where the Kites Go', 'A Field Guide to Storms', 'Copper Valley', 'The Ninth Bell', 'Winter Allotment', 'Small Hours', 'Foxglove Station'];
const FILMS = ['The Last Lighthouse', 'Letters to an Empty House', 'Skyline, 4 a.m.', 'Moss', 'Every Road North', 'The Tide Clock', 'Orchard Season', 'A Short Walk Back'];
const TITLES = ['Low Water', 'The Keeper', 'Letters Home', 'A Door Left Open', 'The Long Way Round', 'Two Suitcases', 'Salt', 'Before the Rain', 'An Honest Mistake', 'Lights Out'];

const url = (kind, name) => `/api/app/${kind}/pretend/${encodeURIComponent(name)}`;
function build() {
  const episodes = new Map();
  const add = (e) => episodes.set(e.id, { checked: true, revision: 1, still: url('still', e.id), ...e, skips: e.places.map((p) => ({ ...p, state: 'in_plex' })) });
  for (const show of SHOWS) {
    const r = dice(show);
    const length = 1300000 + Math.floor(r() * 1500000);
    const [cold, intro, credits] = [r() > 0.5 ? Math.floor(r() * 120000) : 0, 45000 + Math.floor(r() * 50000), 40000 + Math.floor(r() * 50000)];
    for (let season = 1; season <= 1 + Math.floor(r() * 4); season++)
      for (let episode = 1; episode <= 8; episode++) {
        const duration_ms = length + Math.floor(r() * 90000);
        const start_ms = cold && cold + Math.floor(r() * 40000);
        add({ id: `${show}-${season}-${episode}`.toLowerCase().replace(/[^a-z0-9]+/g, '-'), show, show_id: show, season, episode, title: TITLES[(episode + season) % 10], duration_ms, poster: url('poster', show), places: [{ kind: 'intro', start_ms, end_ms: start_ms + intro }, { kind: 'credits', start_ms: duration_ms - credits, end_ms: duration_ms }] });
      }
  }
  for (const film of FILMS) {
    const duration_ms = 5400000 + Math.floor(dice(film)() * 2400000);
    add({ id: `film-${film.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`, show: film, show_id: null, season: null, episode: null, title: '', duration_ms, poster: url('poster', film), places: [{ kind: 'credits', start_ms: duration_ms - 240000, end_ms: duration_ms }] });
  }
  return episodes;
}
/** What `?as=` or `start({as})` can make of it. `slow` answers as a busy server does; `jellyfin` has no Plex. */
const SITUATIONS = ['well', 'asks', 'trouble', 'empty', 'unconnected', 'first', 'account', 'signin', 'down', 'more', 'slow', 'jellyfin'];
/** Folder pairs as the real server sends them, with the saved path each row stands for, and as it keeps them. */
const standing = (folders) => folders.map((f) => ({ ...f, was: f.plex }));
const kept = (folders) => folders.map(({ was, ...f }) => f);

export function start({ port = 0, address = '127.0.0.1' } = {}) {
  const episodes = build();
  const at = (show, season, episode) => episodes.get(`${show}-${season}-${episode}`);
  const now = () => Math.floor(Date.now() / 1000);
  const watched = [[at('harbour-lights', 1, 3), 9 * 60], [at('the-long-orbit', 1, 6), 3 * 3600], [at('paper-foxes', 1, 2), 26 * 3600], [at('night-bus-to-marrow', 1, 8), 30 * 3600], [at('quiet-machines', 1, 1), 50 * 3600], [at('glass-meridian', 1, 4), 74 * 3600], [at('low-tide', 1, 5), 98 * 3600]];
  const asked = [[at('the-long-orbit', 1, 6), 'credits', 'new'], [at('paper-foxes', 1, 2), 'intro', 'change'], [at('tin-comet', 1, 1), 'intro', 'new']];
  const later = (s, by) => ({ start_ms: s.start_ms + by, end_ms: s.end_ms });
  const questions = asked.map(([e, kind, asks]) => {
    const s = e.skips.find((x) => x.kind === kind);
    if (asks === 'new') e.skips = e.skips.filter((x) => x.kind !== kind);
    return { episode: e, kind, asks, start_ms: s.start_ms, end_ms: s.end_ms, was: asks === 'change' ? later(s, 4200) : null };
  });
  at('quiet-machines', 1, 1).skips[1].state = 'waiting';
  const none = at('winter-allotment', 1, 2);
  none.skips = [];
  none.checked = false;
  let as = 'well';
  let first = new Set(['Harbour Lights']);
  let paused = false;
  const undos = new Map();
  const left = new Map();
  const noPlex = () => as === 'unconnected' || as === 'jellyfin';
  const settings = { send: 'auto', whole: true, online: true, introdb_key: false, vision: { enabled: true, base_url: 'http://192.168.1.20:8080/v1', model: 'small-vision' }, plex: { id: 'pretend', name: 'Living room', url: 'http://192.168.1.10:32400', verify_ssl: true, libraries: [{ id: '1', name: 'Shows', on: true }, { id: '2', name: 'Films', on: true }, { id: '3', name: 'Home videos', on: false }], folders: [{ plex: '/tv', here: '/media/tv' }, { plex: '/movies', here: '/media/movies' }] }, watching: 'transcodes', gpu: true, alerts: true, phone: { enabled: true, quiet_from: '22:00', quiet_until: '08:00' }, utc_offset: -new Date().getTimezoneOffset() };
  const rows = (...names) => names.map((name, i) => ({ id: String(i + 1), name, on: true }));
  /** The five things beside skips: nothing on, or with `?as=more` some of everything. */
  const beside = (all) => ({
    previews: { servers: [{ id: 'pretend', name: 'Living room', on: all }, ...(all ? [{ id: 'jf', name: 'Attic', on: true }] : [])], chapters: false, every: 10, quality: 4, hdr: 'hable' },
    loudness: { on: all, libraries: rows('Shows', 'Films') },
    scans: all ? [{ id: 's1', on: true, previews: true, loudness: false, new_only: false, time: '02:00', days: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'], own: null, stop: '07:00', next: null }] : [],
    helpers: all ? [{ id: 'h1', name: 'Basement', url: 'http://192.168.1.30:9494', on: true, state: 'ready', reason: '', works: true, files: 2, folders: [{ app_prefix: '/media/tv', node_prefix: 'D:\\Shows' }], writes: false, writing: false }, { id: 'h2', name: 'Study', url: 'http://192.168.1.31:9494', on: true, state: 'offline', reason: 'Nothing answers at that address.', works: true, files: 1, folders: [], writes: true, writing: true }] : [],
    others: all ? [{ id: 'jf', type: 'jellyfin', name: 'Attic', url: 'https://jellyfin.example', on: true, verify_ssl: true, libraries: rows('Shows', 'Films'), folders: [{ plex: '/data/tv', here: '/media/tv' }] }] : [],
  });
  let extras = beside(false);
  const shown = () => ({ ...extras, others: extras.others.map((o) => ({ ...o, folders: standing(o.folders) })) });
  let besides = [];
  let wrong = 2;
  const turn = (list, change) => list.forEach((r) => change && r.id in change && (r.on = change[r.id]));
  function changeExtras(method, path, b) {
    const [, part, id] = path.split('/');
    if (!part) {
      const { servers, ...p } = b.previews ?? {};
      const { libraries, ...l } = b.loudness ?? {};
      turn(extras.previews.servers, servers);
      turn(extras.loudness.libraries, libraries);
      Object.assign(extras.previews, p);
      Object.assign(extras.loudness, l);
    } else if (part === 'make') besides = [{ id: 'b1', name: b.what === 'loudness' ? 'Loudness' : 'Preview pictures', about: '', state: 'working', share: 0.2 }];
    else {
      const list = part === 'servers' ? 'others' : part;
      if (method === 'DELETE') extras[list] = extras[list].filter((r) => r.id !== id);
      else if (method === 'PATCH') {
        const row = extras[list].find((r) => r.id === id);
        const { libraries, were, ...rest } = b;
        if (libraries) turn(row.libraries, libraries);
        if (rest.folders) rest.folders = kept(rest.folders);
        Object.assign(row, rest);
      } else if (part === 'scans') extras.scans.push({ ...beside(true).scans[0], id: `s${Date.now()}`, stop: '', ...b });
      else if (part === 'helpers') extras.helpers.push({ ...beside(true).helpers[0], id: `h${Date.now()}`, name: 'Workshop', files: 1 });
      else extras.others.push({ ...beside(true).others[0], id: `o${Date.now()}`, type: b.type, name: 'Den', url: b.url });
    }
    return shown();
  }
  let quiet = { enabled: true, windows: [{ start: '18:00', end: '23:30', days: ['mon', 'tue', 'wed', 'thu', 'fri'] }, { start: '10:00', end: '23:30', days: ['sat', 'sun'] }] };
  const expert = { workers: 1, gpu_memory: 2048, gpu_memory_range: [256, 16384], gpu_name: 'Intel graphics', log_level: 'INFO', plex_folder: '/plex' };
  const abilities = [['story', 'Story after the credits', 'On: 121 checked, 121 agreed, 0 wrong since it turned on.', true], ['exact', "Exact version of Plex's skip", 'Watching only: 12 checked, 12 agreed, 0 wrong (12/30 needed).', false]].map(([name, title, text, on]) => ({ name, title, text, on }));
  let keys = [{ id: 'k1', name: 'Marquee', revoked: false }];
  let messages = ['Harbour Lights S01E03', 'The Long Orbit S01E06', 'Moss'].map((title, i) => ({ timestamp: new Date(Date.now() - (i + 1) * 7200000).toISOString(), source: i === 2 ? 'radarr' : 'sonarr', title, status: 'done' }));
  const backups = [1, 26, 75].map((h) => ({ filename: `settings.json.${h}.bak`, mtime: now() - h * 3600, readable: true }));
  let done = [...episodes.values()].filter((e) => e.season === 1 && e.episode < 4 && e.skips.length === 2).slice(0, 24).map((e, i) => ({ id: `c${i}`, at: now() - i * 11000, episode: e, kinds: i % 3 ? ['intro', 'credits'] : ['credits'] }));
  const PROBLEM = { id: 'paused', title: 'Some work stopped', text: 'Reprise stopped it because it kept breaking off before an episode was finished.', do: 'carry_on', episode: null };
  let problems = [];

  /** The name of what he said about one kind, as the real server gives it: a change made on top of another is refused. */
  const seen = (e, kind) => JSON.stringify(e.skips.find((s) => s.kind === kind) ?? null);
  const answer = (e, kind, skip, message) => {
    const undo = `u${undos.size + 1}`;
    undos.set(undo, { e, kind, old: e.skips.find((s) => s.kind === kind) ?? null });
    e.skips = [...e.skips.filter((s) => s.kind !== kind), ...(skip ? [skip] : [])].sort((a, b) => a.start_ms - b.start_ms);
    const q = questions.findIndex((x) => x.episode === e && x.kind === kind);
    if (q >= 0) questions.splice(q, 1);
    return { state: settings.send === 'never' ? 'saved' : 'in_plex', message, skip: skip && { kind, start_ms: skip.start_ms, end_ms: skip.end_ms }, revision: ++e.revision, seen: seen(e, kind), undo };
  };
  const seasonOf = (name) => [...episodes.values()].filter((e) => e.show_id === name);
  const open = (e) => (as === 'asks' ? questions.filter((q) => q.episode === e) : []);

  const get = {
    '/api/app/me': () => ({ signed_in: !['signin', 'account'].includes(as), needs_account: as === 'account', damaged: false, external: false, username: 'nphil', ready: !['first', 'account'].includes(as), version: 'v6.0.0' }),
    '/api/app/home': () => ({ connected: !noPlex(), looked: as !== 'empty', problems, sending: settings.send, watched: as === 'empty' ? [] : watched.map(([e, ago]) => ({ ...e, at: now() - ago, playing: as === 'asks' && e === watched[0][0] })), questions: as === 'asks' ? questions : [], sure: 0, sends_left: 0, paused: paused ? ['manual'] : [] }),
    '/api/app/library': () => ({
      shows: as === 'empty' ? [] : SHOWS.map((name) => ({ id: name, name, poster: url('poster', name), episodes: seasonOf(name).length, questions: seasonOf(name).reduce((n, e) => n + open(e).length, 0) })).sort((a, b) => a.name.localeCompare(b.name)),
      films: as === 'empty' ? [] : [...episodes.values()].filter((e) => !e.show_id).map((e) => ({ id: e.id, name: e.show, poster: e.poster, questions: 0 })),
    }),
    '/api/app/show': (q) => {
      const all = seasonOf(q.get('id'));
      if (!all.length) return null;
      const numbers = [...new Set(all.map((e) => e.season))];
      const season = q.has('season') ? Number(q.get('season')) : 1;
      return { id: all[0].show_id, name: all[0].show, poster: all[0].poster, first: first.has(all[0].show), season, seasons: numbers.map((number) => ({ number, questions: all.filter((e) => e.season === number).reduce((n, e) => n + open(e).length, 0) })), episodes: all.filter((e) => e.season === season).map((e) => ({ ...e, questions: open(e).length })) };
    },
    '/api/app/activity': () => ({ now: paused ? { held: 'you', until: null, episode: null, share: null, waiting: 212, besides } : as === 'empty' ? { held: null, until: null, episode: null, share: null, waiting: 0, besides } : { held: null, until: null, episode: at('copper-valley', 1, 2), share: 0.42, waiting: 212, besides }, problems, done: as === 'empty' ? [] : done }),
    '/api/app/extras': shown,
    '/api/app/settings': () => ({ ...settings, utc_offset: settings.utc_offset + (as === 'trouble' ? 300 : 0), plex: noPlex() ? null : { ...settings.plex, folders: standing(settings.plex.folders) } }),
    '/api/app/settings/expert': () => ({ ...expert, abilities, jobs: ['Whole library', 'New files', 'Harbour Lights'].map((name, i) => ({ id: `j${i}`, name, status: i === 1 ? 'failed' : 'completed', at: new Date(Date.now() - (i + 1) * 5400000).toISOString(), files: 12 * i, error: i === 1 ? 'Plex did not answer' : null })) }),
    '/api/quiet-hours': () => quiet,
    '/api/reprise/clients': () => keys,
    '/api/webhooks/history': () => ({ events: messages }),
    '/api/settings/backups': () => ({ files: [{ name: 'settings.json', backups }] }),
    '/api/logs/history': () => ({ lines: ['Reading Copper Valley, season 1, episode 2', 'Plex did not answer, asking again in a minute', 'Sent the intro of Low Tide, season 1, episode 5 to Plex'].map((msg, i) => ({ ts: new Date(Date.now() - (3 - i) * 60000).toISOString().replace('T', ' '), level: i === 1 ? 'WARNING' : 'INFO', msg })) }),
    '/api/app/plex/servers': () => ({ servers: [{ id: 'a', name: 'Living room', url: 'http://192.168.1.10:32400' }, { id: 'b', name: 'Cabin', url: null }, { id: 'c', name: 'Office', url: 'http://192.168.1.11:32400' }] }),
  };
  const change = {
    '/api/reprise/skips': (b) => {
      const e = episodes.get(b.media_version_id);
      if (b.seen !== undefined && b.seen !== seen(e, b.kind)) return [409, { error: 'changed', message: "This episode's skips changed since you looked. Look again." }];
      if (b.none) return answer(e, b.kind, null, 'Saved. Plex does not skip here now.');
      const film = e.duration_ms;
      let end = b.end_ms;
      // As the real server: credits that stop just short of the end run to it, unless a scene follows them.
      if (b.kind === 'credits' && !b.scene_follows) {
        if (film - end > 0 && film - end < 5000) end = film;
        if (end < film && film >= 180000 && end >= film - 30000) return [422, { error: 'near_end', message: 'These credits stop just before the end. Does a scene follow them?', ask: 'scene_follows' }];
      }
      if (b.kind === 'intro' && end >= film - 2000) return [422, "Plex can't safely skip the last two seconds of an episode."];
      if (b.kind === 'credits' && b.start_ms < 2000) return [422, "Plex can't start the credits in the first two seconds."];
      if (b.media_version_id === 'winter-allotment-1-2' && b.kind === 'intro' && !b.chapter_says_story) return [422, { error: 'chapter_story', message: "The file's chapters call part of this story: skip it anyway?", ask: 'chapter_says_story' }];
      return answer(e, b.kind, { kind: b.kind, start_ms: b.start_ms, end_ms: end, state: 'in_plex', scene: !!b.scene_follows }, 'Saved. Plex skips it now.');
    },
    '/api/reprise/skips/undo': (b) => { const u = undos.get(b.undo); return answer(u.e, u.kind, u.old, 'Undone. Plex has the old one again.'); },
    '/api/app/leave': (b) => {
      const [q] = questions.splice(questions.findIndex((x) => x.episode.id === b.id && x.kind === b.kind), 1);
      q.episode.revision++;
      const key = `${b.id} ${b.kind}`;
      left.set(key, q);
      return { undo: { key } };
    },
    '/api/app/leave/undo': (b) => { const q = left.get(b.undo.key); q.episode.revision++; questions.push(q); return {}; },
    '/api/app/first': (b) => { first = new Set(b.on ? [...first, b.id] : [...first].filter((n) => n !== b.id)); return {}; },
    '/api/app/take-back': (b) => { const d = done.find((x) => x.id === b.id); done = done.filter((x) => x !== d); if (d) d.episode.skips = d.episode.skips.filter((s) => !d.kinds.includes(s.kind)); return {}; },
    '/api/app/settle': () => { problems = []; return {}; },
    '/api/app/settings': (b) => {
      for (const [k, v] of Object.entries(b)) {
        if (k === 'introdb_key') settings[k] = true;
        else if (k in expert) expert[k] = v;
        else if (k === 'plex') {
          const { libraries, database, were, ...rest } = v;
          if (rest.folders) rest.folders = kept(rest.folders);
          Object.assign(settings.plex, rest);
          for (const l of settings.plex.libraries) if (libraries && l.id in libraries) l.on = libraries[l.id];
          if (database !== undefined) expert.plex_folder = database;
        } else settings[k] = typeof v === 'object' ? { ...settings[k], ...v } : v;
      }
      return get['/api/app/settings']();
    },
    '/api/quiet-hours': (b) => (quiet = b),
    '/api/reprise/abilities': (b) => { abilities.find((a) => a.name === b.name).on = b.on; return {}; },
    '/api/reprise/clients': (b) => { keys = [...keys, { id: `k${Date.now()}`, name: b.name, revoked: false }]; return { name: b.name, secret: 'pretend-secret-that-opens-nothing' }; },
    '/api/reprise/alerts/test': () => ({ sent: true, message: '' }),
    '/api/settings/log-level': (b) => { expert.log_level = b.log_level; return {}; },
    '/api/processing/pause': () => { paused = true; return {}; },
    '/api/processing/resume': () => { paused = false; return {}; },
    '/api/webhook-secret/reveal': () => ({ secret: 'pretend-password' }),
    '/api/webhook-secret/regenerate': () => ({ secret: 'pretend-password-2' }),
    '/api/plex/auth/pin': () => ({ id: 1, auth_url: 'about:blank' }),
    '/api/app/plex/libraries': () => ({ libraries: settings.plex.libraries.map(({ id, name }) => ({ id, name })) }),
    '/api/app/plex/connect': () => ({ missing: ['Reprise can\'t see /tv.'] }),
    '/api/auth/login': (b) => (b.password === 'wrong' ? [401, "That username or password isn't right."] : ((as = 'well'), {})),
    '/api/app/account': () => { as = 'first'; return {}; },
    '/api/setup/skip': () => { as = 'unconnected'; return {}; },
  };

  const server = http.createServer(async (req, res) => {
    const u = new URL(req.url, 'http://x');
    const path = decodeURIComponent(u.pathname);
    const send = (status, body, type = 'application/json') => {
      res.writeHead(status, { 'content-type': type, 'content-security-policy': CSP, 'cache-control': type === TYPES['.svg'] ? 'max-age=3600' : 'no-store' });
      res.end(body);
    };
    const json = (value) => (Array.isArray(value) && typeof value[0] === 'number' ? send(value[0], JSON.stringify(typeof value[1] === 'string' ? { error: 'pretend', message: value[1] } : value[1])) : value === null || value === undefined ? send(404, JSON.stringify({ error: 'pretend', message: 'That is not in the pretend library.' })) : send(200, JSON.stringify(value)));
    let text = '';
    for await (const chunk of req) text += chunk;
    if (!path.startsWith('/api/')) {
      if (!extname(path) && SITUATIONS.includes(u.searchParams.get('as'))) {
        as = u.searchParams.get('as');
        paused = false;
        extras = beside(as === 'more');
        if (as === 'jellyfin') extras.others = beside(true).others;
        besides = as === 'more' ? [{ id: 'b1', name: 'Preview pictures', about: 'Shows', state: 'working', share: 0.31 }, { id: 'b2', name: 'Loudness', about: 'Films', state: 'waiting', share: null }] : [];
        problems = as === 'trouble' ? [PROBLEM, { id: 'plex', title: 'Plex does not answer', text: 'Nothing goes to Plex until it does. What you save is kept.', do: null, episode: null }] : [];
      }
      const name = extname(path) ? path : 'index.html';
      try {
        return send(200, await readFile(join(DIST, normalize(name).replace(/^(\.\.[/\\])+/, ''))), TYPES[extname(name)] ?? 'application/octet-stream');
      } catch {
        return send(404, '', 'text/plain');
      }
    }
    if (as === 'down' && path !== '/api/app/me') return json([503, 'Reprise is starting. Try again in a moment.']);
    if (as === 'slow' && req.method === 'GET' && ['/api/app/home', '/api/app/activity', '/api/app/extras'].includes(path)) await new Promise((r) => setTimeout(r, 12000));
    if (req.method !== 'GET') {
      await new Promise((r) => setTimeout(r, as === 'slow' ? 3000 : 120));
      const body = text ? JSON.parse(text) : {};
      if (path.startsWith('/api/app/extras')) return json(changeExtras(req.method, path.slice('/api/app/extras'.length), body));
      if (path.startsWith('/api/jobs/')) {
        const [, , , id, what] = path.split('/');
        besides = what === 'cancel' ? besides.filter((x) => x.id !== id) : besides.map((x) => (x.id === id ? { ...x, state: what === 'pause' ? 'paused' : 'working' } : x));
        return json({});
      }
      if (path.startsWith('/api/nodes/')) {
        const h = extras.helpers.find((n) => path.endsWith(n.id));
        if ('enabled' in body) Object.assign(h, { on: body.enabled, state: body.enabled ? 'ready' : 'disabled' });
        if (body.path_mappings) h.folders = body.path_mappings;
        return json({});
      }
      if (path.endsWith('/health-check/apply') || path.endsWith('/run')) return json(((wrong = 0), {}));
      if (req.method === 'DELETE' && path.startsWith('/api/servers/')) return json(((extras.others = extras.others.filter((o) => !path.endsWith(o.id))), {}));
      if (path.startsWith('/api/app/episode')) return json(null);
      if (req.method === 'DELETE' && path.startsWith('/api/reprise/clients/')) { keys = keys.filter((k) => !path.endsWith(k.id)); return json({}); }
      if (req.method === 'DELETE' && path === '/api/webhooks/history') { messages = []; return json({}); }
      return json(change[path] ? change[path](body) : path.endsWith('/refresh-libraries') || path === '/api/account/password' || path === '/api/auth/logout' || path === '/api/settings/backups/restore' || path === '/api/app/plex/renew' ? {} : null);
    }
    if (get[path]) return json(get[path](u.searchParams));
    if (path.endsWith('/health-check')) return json({ fixable_count: wrong });
    if (path.startsWith('/api/plex/auth/pin/')) return json({ authenticated: true });
    const [, id = '', what = ''] = path.match(/^\/api\/(?:app\/(?:episode|edge)|reprise\/media)\/([^/]+)\/?(.*)$/) ?? [];
    const e = episodes.get(id);
    const picture = (body) => send(200, body, TYPES['.svg']);
    if (path.startsWith('/api/app/poster/')) return picture(poster(path.split('/')[5]));
    if (path.startsWith('/api/app/still/')) return picture(still(path.split('/')[5]));
    if (path.startsWith('/api/app/sheet/')) {
      const [, , , , , key, moment, wide] = path.split('/');
      return picture(edge(episodes.get(key), Number(moment), !!wide).sheet());
    }
    if (!e) return json(null);
    if (path.startsWith('/api/app/episode/')) return json({ ...e, seen: { intro: seen(e, 'intro'), credits: seen(e, 'credits') }, questions: open(e).map(({ episode, ...q }) => q), sending: settings.send !== 'never' });
    if (path.startsWith('/api/app/edge/')) {
      const moment = Number(u.searchParams.get('at'));
      const wide = u.searchParams.has('wide');
      return json({ url: `/api/app/sheet/x/${id}/${moment}${wide ? '/wide' : ''}`, ...edge(e, moment, wide).facts });
    }
    if (what === 'frame') return picture(frame(e, Number(u.searchParams.get('t_ms'))));
    return json(null);
  });
  return new Promise((resolve) => server.listen(port, address, () => resolve({ port: server.address().port, close: () => server.close() })));
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { port } = await start({ port: Number(process.argv[2] ?? 4179), address: process.argv[3] });
  console.log(`http://127.0.0.1:${port}`);
}
