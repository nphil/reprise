import type { Sheet } from './types';

/** Where in which sheet the picture shown at `at` sits: the last one that is not after it. */
export function pictureAt(sheets: Sheet[], at: number): { url: string; ratio: number; style: string } | null {
  for (const sheet of sheets) {
    const { times, columns, url, ratio } = sheet;
    const gap = times.length > 1 ? times[1]! - times[0]! : 0;
    if (!times.length || at < times[0]! - 1 || at > times[times.length - 1]! + gap) continue;
    let i = times.length - 1;
    while (i > 0 && times[i]! > at + 1) i--;
    const rows = Math.ceil(times.length / columns);
    const x = columns > 1 ? ((i % columns) / (columns - 1)) * 100 : 0;
    const y = rows > 1 ? (Math.floor(i / columns) / (rows - 1)) * 100 : 0;
    return { url, ratio, style: `background-image:url("${url}");background-size:${columns * 100}% ${rows * 100}%;background-position:${x}% ${y}%;aspect-ratio:${ratio}` };
  }
  return null;
}

/** The picture he really sees next to an edge: from `at` on (`by` 1) or back (-1), past a fade to black of up to three seconds. */
export function litFrom(sheets: Sheet[], at: number, by: 1 | -1): { at: number; black: boolean } {
  const near = sheets[0];
  if (!near?.times.length) return { at, black: false };
  let i = near.times.findLastIndex((t) => t <= at + 1);
  if (i < 0 || !near.dark[i]) return { at, black: false };
  while (near.dark[i]) i += by;
  return near.times[i] === undefined ? { at, black: false } : { at: near.times[i]!, black: true };
}
