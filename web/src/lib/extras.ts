import { DAYS, plural } from './format';
import type { Extras, Scan } from './types';

/** How a helper machine stands, in words. */
export const STATES: Record<string, string> = { ready: 'Ready', checking: 'Connecting', connecting: 'Connecting', offline: 'Does not answer', update_needed: 'Needs an update', key_refused: 'Does not take the key', access_problem: "Can't open some folders", gpu_lost: 'Lost its graphics card', no_ffmpeg: "Can't read video", temp_problem: 'Has no room to work', disabled: 'Off', duplicate: 'Added twice' };

/** "Every night at 02:00". */
export function when(s: Scan): string {
  if (s.own || !s.days) return 'On its own timetable';
  const hour = Number(s.time!.slice(0, 2));
  const part = hour < 5 || hour > 21 ? 'night' : 'day';
  const names = DAYS.filter(([id]) => s.days!.includes(id)).map(([, name]) => name);
  const week = s.days.length === 7 ? `Every ${part}` : s.days.length === 1 ? `Every ${names[0]}` : s.days.join() === 'mon,tue,wed,thu,fri' ? 'On weekdays' : s.days.join() === 'sat,sun' ? 'At weekends' : names.map((n) => n.slice(0, 3)).join(', ');
  return `${week} at ${s.time}`;
}

/** The second line of each entry in Settings. */
export function stands(x: Extras) {
  const made = x.previews.servers.filter((s) => s.on);
  const loud = x.loudness?.on ? x.loudness.libraries.filter((l) => l.on).length : 0;
  const scans = x.scans.filter((s) => s.on);
  const off = x.helpers.find((h) => h.on && h.state !== 'ready');
  return {
    previews: made.length > 1 ? `On for ${made.length} servers` : made.length ? `On for ${made[0]!.name}` : 'Off',
    loudness: loud ? `On for ${plural(loud, 'library', 'libraries')}` : 'Off',
    scans: scans.length === 1 ? when(scans[0]!) : scans.length ? plural(scans.length, 'scan') : x.scans.length ? 'Off' : 'None',
    helpers: off ? `${off.name}: ${(STATES[off.state] ?? off.state).toLowerCase()}` : x.helpers.length ? plural(x.helpers.length, 'machine') : 'None',
  };
}
