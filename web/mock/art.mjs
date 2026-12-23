// Drawn pictures for a library that does not exist: posters, stills and every moment of every episode.
/** The same words always give the same numbers. */
export function dice(words) {
  let h = 2166136261;
  for (const c of String(words)) h = Math.imul(h ^ c.charCodeAt(0), 16777619);
  return () => {
    h = Math.imul(h ^ (h >>> 15), 2246822507) ^ Math.imul(h ^ (h >>> 13), 3266489909);
    return ((h ^= h >>> 16) >>> 0) / 4294967296;
  };
}
const SKIES = [['#0d1b3e', '#5d3a7a', '#e98a5b'], ['#12323f', '#2f7f86', '#f2d5a0'], ['#1c1433', '#6b2f5c', '#f0a36b'], ['#0a2038', '#336b9a', '#cfe6ea'], ['#26160f', '#a34d2c', '#f7c873'], ['#10241d', '#3c7a58', '#e6dfa4'], ['#1a1a2e', '#44487c', '#b9a7e8'], ['#2b0f1e', '#8f2f4b', '#f4b7a1']];
const safe = (s) => s.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[c]);

/** One view, 160 by 90. `t` moves the light and the hills a little. */
function view(seed, t = 0, id = 's') {
  const r = dice(seed);
  const [top, mid, low] = SKIES[Math.floor(r() * SKIES.length)];
  const sun = 20 + r() * 120 + t * 4;
  const hills = [0, 1, 2].map((i) => {
    const base = 48 + i * 13 + r() * 6;
    const [a, b, c] = [r() * 6, 5 + r() * 9, 14 + r() * 22];
    let d = 'M-2 92';
    for (let x = -2; x <= 162; x += 8) d += `L${x} ${(base - b * Math.sin((x + t * (2 + i * 3)) / c + a) - (3 - i)).toFixed(1)}`;
    return `<path d="${d}L162 92Z" fill="${top}" opacity="${0.45 + i * 0.25}"/>`;
  });
  const what = Math.floor(r() * 4);
  const at = 25 + r() * 105 - t * 6;
  const thing = [
    `<path d="M${at} 84l3-34h6l3 34z" fill="#0b0d14"/><rect x="${at + 2.4}" y="44" width="7" height="6" fill="${low}"/><path d="M${at + 1} 44l5-5 5 5z" fill="#0b0d14"/>`,
    [0, 9, 17, 27, 36].map((x, i) => `<rect x="${at + x - 18}" y="${54 + ((i * 7) % 16)}" width="8" height="40" fill="#0b0d14"/><rect x="${at + x - 16}" y="${60 + ((i * 7) % 16)}" width="1.6" height="2" fill="${low}"/>`).join(''),
    [0, 13, 24].map((x, i) => `<path d="M${at + x - 12} 86l7-${20 + i * 5} 7 ${20 + i * 5}z" fill="#0b0d14"/>`).join(''),
    `<circle cx="${at}" cy="60" r="5" fill="#0b0d14"/><path d="M${at - 7} 92q0-27 7-27t7 27z" fill="#0b0d14"/>`,
  ][what];
  return `<linearGradient id="${id}" x2="0" y2="1"><stop stop-color="${top}"/><stop offset=".55" stop-color="${mid}"/><stop offset="1" stop-color="${low}"/></linearGradient><rect width="160" height="90" fill="url(#${id})"/><circle cx="${sun.toFixed(1)}" cy="${(24 + r() * 26).toFixed(1)}" r="${(5 + r() * 7).toFixed(1)}" fill="${low}" opacity=".9"/>${hills.join('')}${thing}`;
}
const words = (lines, y, size) => lines.map((l, i) => `<text x="80" y="${y + i * size * 1.25}" font-size="${size}" fill="#f3eee6" text-anchor="middle" font-family="Georgia,serif" letter-spacing=".6">${safe(l)}</text>`).join('');
const wrap = (name) => name.toUpperCase().split(' ').reduce((lines, w) => ((lines.at(-1) + w).length < 13 && lines.at(-1) ? [...lines.slice(0, -1), `${lines.at(-1)} ${w}`] : [...lines, w]), ['']).filter(Boolean);
const svg = (w, h, box, inside) => `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="${box}">${inside}</svg>`;

export const poster = (name) => {
  const lines = wrap(name);
  return svg(400, 600, '0 0 60 90', `<svg width="160" height="90" x="-50">${view(name)}</svg><rect width="60" height="90" fill="#07080d" opacity=".18"/><g transform="translate(-50 0)">${words(lines, 88 - lines.length * 8.4, 6.6)}</g>`);
};
export const still = (seed) => svg(960, 540, '0 0 160 90', view(seed, 0.5));

/** When the scene changes: a cut every few seconds, and one exactly at each end of a skip, with a second of black before the credits. */
export function cutsOf(e) {
  const r = dice(e.id);
  const cuts = [0];
  while (cuts.at(-1) < e.duration_ms) cuts.push(cuts.at(-1) + 2200 + Math.floor(r() * 6500));
  const ends = e.places.flatMap((p) => [p.start_ms, p.end_ms]);
  return [...cuts.filter((c) => c < e.duration_ms && ends.every((x) => Math.abs(x - c) > 1500)), ...ends].sort((a, b) => a - b);
}
const black = (e, t) => e.places.some((p) => p.kind === 'credits' && t >= p.start_ms - 1000 && t < p.start_ms);
function moment(e, cuts, t, id) {
  if (black(e, t)) return '<rect width="160" height="90"/>';
  const i = cuts.findLastIndex((c) => c <= t);
  const place = e.places.find((p) => t >= p.start_ms && t < p.end_ms);
  if (place?.kind === 'credits') return `<rect width="160" height="90" fill="#050507"/>${words(['Directed by', 'M. Vale', 'Written by', 'Ines Corr', 'Music by', 'Tomas Reed'], 74 - ((t - place.start_ms) / 260) % 60, 6)}`;
  return view(`${e.show}${place ? 'intro' : e.id}${i}`, (t - cuts[i]) / 6000, id) + (place && t - place.start_ms < 9000 ? words(wrap(e.show), 42, 13) : '');
}
export const frame = (e, t) => svg(960, 540, '0 0 160 90', moment(e, cutsOf(e), t, 's'));

/** The sheet around one moment, as `reprise/frames.py` makes it. */
export function edge(e, at, wide) {
  const [step, reach] = wide ? [2000, 60000] : [1000 / 24, 5000];
  const from = Math.max(0, at - reach);
  const times = [];
  for (let t = from; t <= Math.min(at + reach, e.duration_ms) && times.length < 240; t += step) times.push(Math.round(t));
  const cuts = cutsOf(e);
  const rows = 20;
  return {
    facts: { columns: 12, rows, ratio: 16 / 9, times, dark: times.flatMap((t, i) => (black(e, t) ? [i] : [])), cuts: wide ? [] : cuts.filter((c) => c >= from && c <= at + reach) },
    sheet: () => svg(192 * 12, 108 * rows, `0 0 1920 ${90 * rows}`, times.map((t, i) => `<svg x="${(i % 12) * 160}" y="${Math.floor(i / 12) * 90}" width="160" height="90">${moment(e, cuts, t, `s${i}`)}</svg>`).join('')),
  };
}
