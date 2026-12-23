// Every screen, at every size, at 200 % text and in every theme: nothing runs out of the page, nothing is cut off, all
// text can be read and everything to tap is big enough. node check/layout.mjs [part of a name]     SHARD=0/4 for a part.
import { readFile } from 'node:fs/promises';
import { sleep, start } from './browser.mjs';
import { SCREENS } from './screens.mjs';

const only = process.argv[2] ?? '';
const [part, parts] = (process.env.SHARD ?? '0/1').split('/').map(Number);
const THEMES = [...new Set((await readFile(new URL('../src/styles/themes.css', import.meta.url), 'utf8')).matchAll(/data-theme=["']?([a-z0-9-]+)/g).map((m) => m[1]))];
const LIGHT = new RegExp((await readFile(new URL('../public/assets/theme.js', import.meta.url), 'utf8')).match(/scheme = \/(.*)\/\.test/)[1]);
const SIZES = [[320, 640], [390, 844], [844, 390], [768, 1024], [1024, 768], [1440, 900], [2560, 1300]];

const look = (what) => {
  const rgb = (s) => { const m = s.match(/[\d.]+/g)?.map(Number) ?? [0, 0, 0, 0]; return /^color\(srgb/.test(s) ? [m[0] * 255, m[1] * 255, m[2] * 255, m[3] ?? 1] : [m[0], m[1], m[2], m[3] ?? 1]; };
  const over = (a, b) => [0, 1, 2].map((i) => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const light = (c) => { const f = (v) => ((v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
  const ratio = (a, b) => { const [x, y] = [light(a), light(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  const canvas = rgb(getComputedStyle(document.documentElement).backgroundColor);
  const top = document.querySelector('dialog[open]') ?? document.body;
  const behind = (e) => { const stack = []; for (let n = e; n && n !== document.documentElement; n = n.parentElement) { const c = rgb(getComputedStyle(n).backgroundColor); if (c[3] > 0) { stack.push(c); if (c[3] >= 1) break; } } return stack.reverse().reduce((b, c) => over(c, b), canvas); };
  const seen = (e) => { let o = 1; for (let n = e; n; n = n.parentElement) o *= +getComputedStyle(n).opacity; return o; };
  const slides = (e) => e.closest('.tray,.tiles');
  const found = [];
  if (what !== 'colour' && document.documentElement.scrollWidth > innerWidth + 1) found.push(`the page is ${document.documentElement.scrollWidth} wide`);
  const walk = document.createTreeWalker(top, NodeFilter.SHOW_TEXT);
  const done = new Set();
  while (walk.nextNode()) {
    const text = walk.currentNode.textContent.trim();
    const e = walk.currentNode.parentElement;
    if (!text || done.has(e) || e.closest('script,style,.skip,[hidden],svg')) continue;
    done.add(e);
    const css = getComputedStyle(e);
    const box = e.getBoundingClientRect();
    if (css.visibility === 'hidden' || !e.getClientRects().length) continue;
    const name = `"${text.slice(0, 28)}"`;
    if (!e.closest(':disabled,[data-theme]:not(html)') && seen(e) > 0.9) {
      const bg = behind(e); const px = parseFloat(css.fontSize); const r = ratio(over(rgb(css.color), bg), bg);
      if (r < (px >= 24 || (px >= 18.6 && +css.fontWeight >= 700) ? 3 : 4.5)) found.push(`${name} contrast ${r.toFixed(2)}`);
    }
    if (what === 'colour') continue;
    if (!box.width || !box.height) { found.push(`${name} has no room`); continue; }
    if ((box.right > innerWidth + 1 || box.left < -1) && !slides(e)) found.push(`${name} runs out of the page`);
    if (/hidden|clip/.test(css.overflowX) && e.scrollWidth > e.clientWidth + 1) found.push(`${name} is cut off`);
    for (let n = e.parentElement; n && n !== top; n = n.parentElement) {
      const c = getComputedStyle(n); const r = n.getBoundingClientRect();
      if (/auto|scroll/.test(c.overflowY + c.overflowX)) break;
      if (/hidden|clip/.test(c.overflowY) && (box.top < r.top - 1 || box.bottom > r.bottom + 1 || box.right > r.right + 1)) { found.push(`${name} is cut by its frame`); break; }
    }
  }
  if (what !== 'colour') for (const b of top.querySelectorAll('button,a,input,[role=slider]')) {
    const r = b.getBoundingClientRect();
    if (r.width && !b.closest('.skip') && !b.matches('.skip,.grip') && Math.min(r.width, r.height) < 43.5) found.push(`small to tap: ${(b.innerText || b.ariaLabel || b.className).slice(0, 20)} ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  // words over words: two texts that touch, unless one is a layer above the page
  if (what !== 'colour') {
    const texts = [...done].filter((e) => !e.closest('.rail,.do,.shot,.film') && e.getClientRects().length).map((e) => { const g = document.createRange(); g.selectNodeContents(e); return [e, g.getBoundingClientRect()]; }).filter(([, r]) => r.width);
    for (let i = 0; i < texts.length; i++) for (let j = i + 1; j < texts.length; j++) {
      const [[a, p], [b, q]] = [texts[i], texts[j]];
      if (!a.contains(b) && !b.contains(a) && !slides(a) && Math.min(p.right, q.right) - Math.max(p.left, q.left) > 2 && Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top) > Math.min(p.height, q.height) * 0.3) found.push(`"${a.innerText.slice(0, 18)}" lies over "${b.innerText.slice(0, 18)}"`);
    }
  }
  return [...new Set(found)].slice(0, 6);
};

const b = await start();
const wrong = [];
let views = 0;
const check = async (label, what = '') => {
  views++;
  const found = await b.js(`(${look})(${JSON.stringify(what)})`);
  if (!found) wrong.push(`${label}: could not be looked at`);
  else if (found.length) wrong.push(`${label}: ${found.join('; ')}`);
};
for (const [i, [name, path, options = {}]] of SCREENS.entries()) {
  if (i % parts !== part || !name.includes(only)) continue;
  await b.size(1440, 900);
  try { await b.open(path, options); } catch (e) { wrong.push(`${name}: ${e.message}`); continue; }
  await b.js(`document.head.insertAdjacentHTML('beforeend','<style>*{transition:none!important;animation:none!important}</style>')`);
  for (const theme of THEMES) {
    await b.js(`document.documentElement.dataset.theme='${theme}';document.documentElement.dataset.scheme='${LIGHT.test(theme) ? 'light' : 'dark'}'`);
    await check(`${name}, ${theme}`, 'colour');
  }
  await b.js(`document.documentElement.dataset.theme='lucent-dark';document.documentElement.dataset.scheme='dark'`);
  for (const zoom of [1, 2]) {
    await b.js(`document.documentElement.style.fontSize='${zoom * 100}%'`);
    for (const [w, h] of SIZES) {
      await b.size(w, h, 1, w < 1100);
      await sleep(120);
      await check(`${name}, ${w}x${h}${zoom > 1 ? ', 200 % text' : ''}`);
    }
  }
}
await b.stop();
console.log(`${views} views, ${wrong.length} with something wrong, ${b.errors.length} page errors`);
for (const line of [...wrong, ...b.errors].slice(0, 80)) console.log(line);
process.exit(wrong.length || b.errors.length ? 1 : 0);
