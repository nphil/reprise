import type { Episode, Kind, Question } from './types';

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

const midnight = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
/** "Today", "Yesterday", "Sunday", "12 December" */
export function day(at: number): string {
  const then = new Date(at * 1000);
  const back = Math.round((midnight(new Date()) - midnight(then)) / 86400000);
  if (back < 2) return back < 1 ? 'Today' : 'Yesterday';
  return then.toLocaleDateString('en-GB', back < 7 ? { weekday: 'long' } : { day: 'numeric', month: 'long' });
}
/** "just now", "20 min ago", "3 h ago", "yesterday" */
export function ago(at: number): string {
  const minutes = Math.floor((Date.now() / 1000 - at) / 60);
  if (minutes < 2) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 720) return `${Math.floor(minutes / 60)} h ago`;
  const name = day(at);
  return name === 'Today' || name === 'Yesterday' ? name.toLowerCase() : `on ${name}`;
}

export const KIND: Record<Kind, string> = { intro: 'Intro', credits: 'Credits' };
export const KINDS: Kind[] = ['intro', 'credits'];
export const place = (e: Pick<Episode, 'season' | 'episode'>) => (e.episode === null ? '' : e.season ? `Season ${e.season}, episode ${e.episode}` : `Special ${e.episode}`);
export const short = (e: Pick<Episode, 'season' | 'episode'>) => (e.episode === null ? 'Film' : `S${e.season ?? 0} E${e.episode}`);
/** A skip that runs to the end of the file (the last second is forgiven). */
export const toEnd = (end: number, duration: number) => end >= duration - 1500;

export function asking(q: Pick<Question, 'kind' | 'asks'>): string {
  if (q.asks === 'change') return `Is this ${q.kind === 'intro' ? 'intro' : 'credits skip'} better?`;
  return q.kind === 'intro' ? 'Is this the intro?' : 'Are these the credits?';
}

export const DAYS = [['mon', 'Monday'], ['tue', 'Tuesday'], ['wed', 'Wednesday'], ['thu', 'Thursday'], ['fri', 'Friday'], ['sat', 'Saturday'], ['sun', 'Sunday']] as const;
