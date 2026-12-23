/** What the server says when it refuses: one sentence for the screen. */
export interface Trouble {
  text: string;
  status: number;
}

export type Kind = 'intro' | 'credits';
export interface Skip {
  kind: Kind;
  start_ms: number;
  end_ms: number;
  set_by: 'you' | 'reprise' | 'plex';
  state: 'in_plex' | 'waiting' | 'saved' | 'question';
}
export interface Episode {
  id: string;
  show: string;
  season: number | null;
  episode: number | null;
  title: string;
  duration_ms: number;
  still: string;
  poster: string;
  skips: Skip[];
}
export interface Watched extends Episode {
  when: string;
}
export interface Home {
  /** One sentence. `bad` only when something needs him. */
  status: { bad: boolean; text: string; to: string | null };
  watching: boolean;
  last: Watched | null;
  before: Watched[];
  questions: Question[];
}
export interface Question {
  episode: Episode;
  kind: Kind;
}

/** GET /api/reprise/skips */
export interface SkipView {
  episode: Pick<Episode, 'title' | 'show' | 'season' | 'episode' | 'duration_ms'>;
  revision: number;
  skips: Skip[];
}
/** POST /api/reprise/skips and /undo */
export interface Answer {
  state: 'in_plex' | 'waiting' | 'saved';
  message: string;
  skip: Pick<Skip, 'kind' | 'start_ms' | 'end_ms'> | null;
  revision: number;
  undo: string;
}

/** One picture holding many small ones in a grid, each with its moment. */
export interface Sheet {
  url: string;
  columns: number;
  times: number[];
  /** Width by height of one picture. */
  ratio: number;
  /** Which of them are black: a fade says nothing about what is seen. */
  dark: boolean[];
}
/** The pictures around both ends of a skip: `near` every picture, `far` a rough row. */
export interface Edges {
  near: [Sheet, Sheet];
  far: [Sheet, Sheet];
  cuts: [number[], number[]];
}

export interface Show {
  name: string;
  poster: string;
  episodes: number;
  skips: number;
  questions: number;
  first: boolean;
}
export interface ShowPage {
  name: string;
  poster: string;
  first: boolean;
  seasons: { number: number; episodes: Episode[] }[];
}

export interface Done {
  id: string;
  at: string;
  episode: Pick<Episode, 'id' | 'show' | 'season' | 'episode' | 'poster'>;
  what: string;
  undone: boolean;
}
export interface Activity {
  now: { text: string; share: number; waiting: number } | null;
  days: { day: string; items: Done[] }[];
}

export interface Hours {
  days: number[];
  from: string;
  to: string;
}
export interface Settings {
  send: 'never' | 'asked' | 'sure';
  library: boolean;
  plex: { name: string; ok: boolean; text: string };
  libraries: { id: string; name: string; on: boolean }[];
  online: boolean;
  picture_check: boolean;
  sonarr: string;
  watching: 'off' | 'converting' | 'always';
  quiet_on: boolean;
  quiet: Hours[];
  card: boolean;
  alerts: boolean;
  phone: boolean;
  phone_from: string;
  phone_to: string;
  version: string;
}
