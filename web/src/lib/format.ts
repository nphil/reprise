import type { Episode, Kind } from './types';

export const plural = (n: number, one: string, many = one + 's') => `${n.toLocaleString('en')} ${n === 1 ? one : many}`;

/** "1:32", "1:02:09", and with `fine` the tenth too: "1:32.4" */
export function clock(ms: number, fine = false): string {
  const tenths = Math.max(0, fine ? Math.floor(ms / 100) : Math.floor(ms / 1000) * 10);
  const s = Math.floor(tenths / 10);
  const h = Math.floor(s / 3600);
  const two = (n: number) => String(n).padStart(2, '0');
  const rest = `${h ? two(Math.floor(s / 60) % 60) : Math.floor(s / 60)}:${two(s % 60)}`;
  return `${h ? `${h}:` : ''}${rest}${fine ? `.${tenths % 10}` : ''}`;
}
/** "1 min 33 s" */
export function long(ms: number): string {
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s} s` : s % 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s / 60} min`;
}

export const KIND: Record<Kind, string> = { intro: 'Intro', credits: 'Credits' };
export const KINDS: Kind[] = ['intro', 'credits'];
export const place = (e: Pick<Episode, 'season' | 'episode'>) => (e.season === null ? '' : `Season ${e.season}, episode ${e.episode}`);
/** A skip that runs to the end of the file (the last second is forgiven). */
export const toEnd = (end: number, duration: number) => end >= duration - 1500;
