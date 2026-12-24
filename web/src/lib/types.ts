/** What the server says when it refuses: one sentence for the screen. */
export interface Trouble {
  text: string;
  /** What has to be said before it can be done. */
  ask?: string;
  status: number;
}

/** GET /api/app/me */
export interface Me {
  signed_in: boolean;
  needs_account: boolean;
  damaged: boolean;
  external: boolean;
  username: string | null;
  ready: boolean;
  version: string | null;
}

export type Kind = 'intro' | 'credits';
export interface Span {
  start_ms: number;
  end_ms: number;
}
export interface Skip extends Span {
  kind: Kind;
  state: 'in_plex' | 'waiting' | 'saved';
}
/** An episode, or a film: that has no season. */
export interface Episode {
  id: string;
  show: string;
  show_id: string | null;
  season: number | null;
  episode: number | null;
  title: string;
  duration_ms: number;
  still: string;
  poster: string;
  checked: boolean;
  revision: number;
  skips: Skip[];
}
export interface Question extends Span {
  episode: Episode;
  kind: Kind;
  /** `change`: he set it, and there is a better place. `again`: he took it out, and Plex has one again. */
  asks: 'new' | 'change' | 'again' | 'story';
  was: Span | null;
}
/** GET /api/app/episode/<id> */
export interface EpisodePage extends Episode {
  questions: Omit<Question, 'episode'>[];
  /** Whether anything goes to Plex at all. */
  sending: boolean;
}

export interface Watched extends Episode {
  /** Seconds since 1970. */
  at: number;
  playing: boolean;
}
export interface Problem {
  id: string;
  title: string;
  text: string;
  do: 'carry_on' | 'look' | null;
  episode: string | null;
}
export type Sending = 'never' | 'ask' | 'auto' | 'some';
export interface Home {
  connected: boolean;
  looked: boolean;
  problems: Problem[];
  sending: Sending;
  watched: Watched[];
  questions: Question[];
  sure: number;
  sends_left: number;
  paused: string[];
}

/** POST /api/reprise/skips and /undo */
export interface Answer {
  state: 'in_plex' | 'waiting' | 'saved';
  message: string;
  skip: (Span & { kind: Kind }) | null;
  revision: number;
  undo: string;
}

/** The pictures around one end of a skip: one picture holding many small ones in a grid, each with its moment. */
export interface Edge {
  url: string;
  columns: number;
  rows: number;
  /** Width by height of one picture. */
  ratio: number;
  times: number[];
  /** Which of them are black: a fade says nothing about what is seen. */
  dark: number[];
  /** Where the scene changes. */
  cuts: number[];
}

export interface Show {
  id: string;
  name: string;
  poster: string;
  episodes: number;
  questions: number;
}
export type Film = Omit<Show, 'episodes'>;
export interface Library {
  shows: Show[];
  films: Film[];
}
export interface ShowPage {
  id: string;
  name: string;
  poster: string;
  first: boolean;
  season: number | null;
  seasons: { number: number | null; questions: number }[];
  episodes: (Episode & { questions: number })[];
}

export interface Done {
  id: string;
  at: number;
  episode: Episode;
  kinds: Kind[];
}
export interface Work {
  held: 'you' | 'quiet' | 'watching' | null;
  until: string | null;
  episode: Episode | null;
  share: number | null;
  waiting: number;
}
export interface Activity {
  now: Work;
  problems: Problem[];
  done: Done[];
}

export interface PlexServer {
  id: string;
  name: string;
  url: string;
  verify_ssl: boolean;
  libraries: { id: string; name: string; on: boolean }[];
  folders: { plex: string; here: string }[];
}
export interface Settings {
  send: Sending;
  whole: boolean;
  online: boolean;
  introdb_key: boolean;
  vision: { enabled: boolean; base_url: string; model: string };
  plex: PlexServer | null;
  watching: 'never' | 'transcodes' | 'any';
  gpu: boolean;
  alerts: boolean;
  phone: { enabled: boolean; quiet_from: string; quiet_until: string };
}
export interface Hours {
  start: string;
  end: string;
  days: string[];
}
export interface Quiet {
  enabled: boolean;
  windows: Hours[];
}
export interface Ability {
  name: string;
  title: string;
  text: string;
  on: boolean;
}
export interface Expert {
  workers: number | null;
  gpu_memory: number;
  gpu_memory_range: [number, number];
  gpu_name: string;
  log_level: string;
  plex_folder: string;
  abilities: Ability[];
  jobs: { id: string; name: string; status: string; at: string; files: number; error: string | null }[];
}
