import { get } from './api';
import type { Edge, Skip } from './types';

/** How long one picture stays when the file has not said so yet. */
export const FRAME = 1000 / 23.976;

/** A server with its hands full may answer later: it is asked three times. */
async function patiently<T>(ask: () => Promise<T>): Promise<T> {
  for (let left = 2; ; left--)
    try {
      return await ask();
    } catch (error) {
      if (!left) throw error;
      await new Promise((r) => setTimeout(r, 2000));
    }
}

const known = new Map<string, Promise<Edge>>();
/** The pictures around one moment, asked once and ready to paint: every one close by, or with `wide` a rough row. */
export function edge(id: string, at: number, wide = false): Promise<Edge> {
  const key = `${id}?at=${Math.max(0, Math.round(at))}${wide ? '&wide=1' : ''}`;
  let found = known.get(key);
  if (!found) {
    found = patiently(() => get<Edge>(`/api/app/edge/${key}`)).then(async (e) => {
      const image = new Image();
      image.src = e.url;
      await image.decode().catch(() => undefined);
      return e;
    });
    found.catch(() => known.delete(key));
    known.set(key, found);
    if (known.size > 80) known.delete(known.keys().next().value!);
  }
  return found;
}
/** Get the pictures of skips he will likely open next, one after the other, so they are there before he taps. */
export async function ahead(id: string, skips: Pick<Skip, 'start_ms' | 'end_ms'>[]) {
  for (const wide of [false, true])
    for (const s of skips)
      for (const at of [s.start_ms, s.end_ms]) if (!document.hidden) await edge(id, at, wide).catch(() => undefined);
}

/** Where in which sheet the picture shown at `at` sits: the last one that is not after it. */
export function pictureAt(sheets: Edge[], at: number): { url: string; ratio: number; style: string } | null {
  for (const sheet of sheets) {
    const { times, columns, rows, url, ratio } = sheet;
    const gap = times.length > 1 ? times[1]! - times[0]! : 0;
    if (!times.length || at < times[0]! - 1 || at > times[times.length - 1]! + gap) continue;
    let i = times.length - 1;
    while (i > 0 && times[i]! > at + 1) i--;
    const x = columns > 1 ? ((i % columns) / (columns - 1)) * 100 : 0;
    const y = rows > 1 ? (Math.floor(i / columns) / (rows - 1)) * 100 : 0;
    return { url, ratio, style: `background-image:url("${url}");background-size:${columns * 100}% ${rows * 100}%;background-position:${x}% ${y}%;aspect-ratio:${ratio}` };
  }
  return null;
}

/** The picture right before `at`, or right after it. */
export function stepFrom(near: Edge | null, at: number, by: 1 | -1): number {
  const times = near?.times ?? [];
  const next = by > 0 ? times.find((t) => t > at + 1) : times.findLast((t) => t < at - 1);
  // Past the pictures we have, or none there: the length of one picture.
  return next !== undefined && Math.abs(next - at) < 200 ? next : at + by * FRAME;
}

/** The picture he really sees next to an edge: from `at` on (`by` 1) or back (-1), past a fade to black of up to three seconds. */
export function litFrom(near: Edge | null, at: number, by: 1 | -1): { at: number; black: boolean } {
  if (!near?.times.length) return { at, black: false };
  let i = near.times.findLastIndex((t) => t <= at + 1);
  if (i < 0 || !near.dark.includes(i)) return { at, black: false };
  while (near.dark.includes(i)) i += by;
  return near.times[i] === undefined ? { at, black: false } : { at: near.times[i]!, black: true };
}
