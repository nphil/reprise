import { Failed, get, post, troubleOf } from './api';
import { KINDS, toEnd } from './format';
import { edge } from './pictures';
import { answer, settled, unanswer } from './questions.svelte';
import type { Answer, Edge, EpisodePage, Kind, Span } from './types';

type Two<T> = [T, T];
/** What became of the last thing he did to a skip, with the way back. */
interface Outcome {
  state: Answer['state'] | null;
  message: string;
  undo: (() => void) | null;
  undone?: boolean;
}

/** The server takes credits that end closer than this to the end of the file all the way there, unless he says a
 * scene follows them. */
const TAKEN_TO_THE_END_MS = 5000;
const spot = (s: Span | null) => s && `${s.start_ms} ${s.end_ms}`;
/** Whether these are two different skips. Plex keeps one within a few milliseconds of what it was told. */
const apart = (a: Span | null, b: Span | null) => (a && b ? Math.abs(a.start_ms - b.start_ms) > 1000 || Math.abs(a.end_ms - b.end_ms) > 1000 : a !== b);

/** The episode he is working on: its intro and its credits, each complete on its own, and which of them is shown. */
export class Edit {
  view = $state<EpisodePage | null>(null);
  kind = $state<Kind>('intro');
  /** The page itself did not load. */
  lost = $state('');
  readonly id: string;
  readonly sides: Record<Kind, Side>;
  /** One request at a time: each save names the revision the one before it left. */
  private line: Promise<unknown> = Promise.resolve();

  constructor(id: string, kind: Kind | null) {
    this.id = id;
    this.sides = { intro: new Side(this, 'intro'), credits: new Side(this, 'credits') };
    void this.load(kind);
  }

  get side() {
    return this.sides[this.kind];
  }

  turn<T>(work: () => Promise<T>): Promise<T> {
    const mine = this.line.then(work);
    this.line = mine.catch(() => undefined);
    return mine;
  }

  /** The episode as the server holds it now, without a question he has just answered. */
  private fetch = async (): Promise<EpisodePage> => {
    const page = await get<EpisodePage>(`/api/app/episode/${encodeURIComponent(this.id)}`);
    return { ...page, questions: page.questions.filter((q) => !settled(this.id, q.kind)) };
  };

  load = async (kind: Kind | null) => {
    this.lost = '';
    try {
      this.view = await this.fetch();
      this.kind = kind ?? this.view.questions[0]?.kind ?? KINDS.find((k) => this.view!.skips.some((s) => s.kind === k)) ?? 'intro';
      for (const k of KINDS) this.sides[k].reset();
    } catch (error) {
      this.lost = troubleOf(error).text;
    }
  };

  show = (kind: Kind) => {
    this.kind = kind;
    this.sides[kind].open();
  };

  /** What the server holds now, after `changed` was put back or because something else changed the episode. A skip he is
   * moving stays as he has it, and he is told when it was changed elsewhere meanwhile; the others follow. One that was
   * just saved already shows the server's answer (`saved`). */
  refresh = async (changed: Side | null, saved = false) => {
    const was = KINDS.map((k) => this.sides[k].from);
    this.view = await this.fetch();
    for (const [i, k] of KINDS.entries()) {
      const side = this.sides[k];
      if (side === changed) {
        if (!saved) side.renew();
      } else if (side.dirty) {
        if (apart(side.from, was[i]!)) side.overtaken();
      } else if (spot(side.from) !== spot(was[i]!)) side.reset();
    }
  };
}

/** One skip under his hands: where it stands, where he moved it, and what became of it. */
export class Side {
  private readonly edit: Edit;
  readonly kind: Kind;
  #start = $state(0);
  #end = $state(0);
  /** Where it stood when he took it up; null while there is no skip and he is not putting one in. */
  private base = $state.raw<Span | null>(null);
  /** He is putting in a skip that was not there. */
  adding = $state(false);
  /** He said a scene follows the credits. */
  private scene = $state(false);
  /** Where it ended before it was taken to the end of the file, for "A scene follows" to go back to. */
  private short: number | null = null;
  busy = $state(false);
  failed = $state('');
  done = $state.raw<Outcome | null>(null);
  /** Around each end: every picture close by, and a rough row further out. */
  near = $state.raw<Two<Edge | null>>([null, null]);
  far = $state.raw<Two<Edge | null>>([null, null]);
  /** The skip he said to take although the file's chapters call part of it the story. */
  private story = '';
  /** What only he knows about the skip as it stands, by the name its answer is sent under. */
  private unsure = $state.raw({ about: '', at: '' });
  /** The request under way for it; false when it was refused or the server holds something else than he sent. */
  pending: Promise<boolean> = Promise.resolve(true);
  /** The moments its pictures were fetched round; null until it is looked at. */
  private looked: Two<number> | null = null;

  constructor(edit: Edit, kind: Kind) {
    this.edit = edit;
    this.kind = kind;
  }

  private get duration() {
    return this.edit.view?.duration_ms ?? 0;
  }
  get skip() {
    return this.edit.view?.skips.find((s) => s.kind === this.kind) ?? null;
  }
  get question() {
    return this.edit.view?.questions.find((q) => q.kind === this.kind) ?? null;
  }
  /** What he is asked about, or what is there. */
  get from(): Span | null {
    return this.question ?? this.skip;
  }

  get start() {
    return this.#start;
  }
  set start(at: number) {
    this.#start = Math.round(at);
  }
  get end() {
    return this.#end;
  }
  /** What the server would change it to is shown at once: the end of the file. */
  set end(at: number) {
    const ms = Math.round(at);
    this.#end = this.kind === 'credits' && !this.scene && ms > this.duration - TAKEN_TO_THE_END_MS ? this.duration : ms;
  }
  get editing() {
    return !!this.base || this.adding;
  }
  /** The screen shows something the server does not hold. */
  get dirty() {
    const was = this.base;
    return was ? was.start_ms !== this.#start || was.end_ms !== this.#end : this.adding;
  }
  /** Credits that run to the end of the file. */
  get closing() {
    return this.kind === 'credits' && this.editing && this.#end >= this.duration;
  }
  private get at() {
    return `${this.#start} ${this.#end}`;
  }
  /** What he has to answer before this can be saved. */
  get asked() {
    return this.unsure.at === this.at ? this.unsure.about : '';
  }

  /** What the server holds after his change, with what was said about it. The pictures stay where the times do. */
  renew() {
    const { done } = this;
    if (spot(this.from) !== spot(this.base)) this.reset();
    this.done = done;
  }
  /** It was changed elsewhere while he was moving it: his times stay, and Save means them. */
  overtaken() {
    const { from } = this;
    this.base = from && { start_ms: from.start_ms, end_ms: from.end_ms };
    this.adding = !from;
    this.failed = 'This was changed somewhere else meanwhile. Save puts yours in its place.';
  }

  /** Back to what the server holds, with nothing said about it. */
  reset() {
    const { duration, question } = this;
    let span: Span | null = question ?? this.skip;
    const kept = !question && !!this.skip?.scene;
    this.scene = kept;
    this.short = null;
    if (span && this.kind === 'credits' && !kept && span.end_ms < duration) {
      // A proposal that close to the end is taken all the way there when he accepts it. A skip he has is where it is,
      // unless only the last second is missing and he did not say that a scene follows.
      if (question ? span.end_ms > duration - TAKEN_TO_THE_END_MS : toEnd(span.end_ms, duration)) {
        this.short = span.end_ms;
        span = { start_ms: span.start_ms, end_ms: duration };
      } else this.scene = span.end_ms > duration - TAKEN_TO_THE_END_MS;
    }
    this.base = span && { start_ms: span.start_ms, end_ms: span.end_ms };
    this.#start = span?.start_ms ?? 0;
    this.#end = span?.end_ms ?? 0;
    this.adding = false;
    this.clear();
    this.near = [null, null];
    this.far = [null, null];
    this.looked = null;
    if (this.edit.kind === this.kind) this.open();
  }
  private clear() {
    this.done = null;
    this.failed = '';
    this.unsure = { about: '', at: '' };
    this.story = '';
  }

  /** Its pictures are fetched when it is first looked at. */
  open() {
    if (!this.editing || this.looked) return;
    this.looked = [this.#start, this.#end];
    this.look(0);
    this.look(1);
  }

  add = () => {
    const { duration } = this;
    this.clear();
    this.adding = true;
    this.scene = false;
    [this.#start, this.#end] = this.kind === 'intro' ? [0, Math.min(90000, duration)] : [Math.max(0, duration - 90000), duration];
    this.looked = null;
    this.open();
  };

  /** After a big move the pictures around the new place are fetched, for that end alone. */
  follow = () => {
    const { looked } = this;
    if (!this.editing || !looked) return;
    for (const i of [0, 1] as const) {
      const at = i ? this.#end : this.#start;
      const times = this.near[i]?.times;
      if (times?.length && (at < times[0]! + 500 || at > times.at(-1)! - 500) && Math.abs(at - looked[i]) > 500) this.look(i);
    }
  };

  private look(i: 0 | 1) {
    const at = i ? this.#end : this.#start;
    const looked = this.looked!;
    looked[i] = at;
    const put = (which: 'near' | 'far') => (found: Edge) => {
      if (this.looked !== looked || looked[i] !== at) return;
      const both: Two<Edge | null> = [...this[which]];
      both[i] = found;
      this[which] = both;
    };
    const none = () => undefined; // the sharp pictures still come, and every button works without the strip
    void edge(this.edit.id, at).then(put('near'), none).then(() => edge(this.edit.id, at, true)).then(put('far'), none);
  }

  /** One request at a time for this skip; what it says lands here, whatever is shown by then. */
  private run(work: () => Promise<boolean | void>): Promise<boolean> {
    if (this.busy) return this.pending;
    this.busy = true;
    this.failed = '';
    this.pending = this.edit
      .turn(work)
      .then(
        (held) => held !== false,
        (error: unknown) => {
          const trouble = troubleOf(error);
          if (trouble.ask === 'scene_follows' || trouble.ask === 'chapter_says_story') this.unsure = { about: trouble.ask, at: this.at };
          else this.failed = trouble.text;
          return false;
        },
      )
      .finally(() => (this.busy = false));
    return this.pending;
  }

  /** Refused because something about the episode changed since: where that was not this skip, it is sent once more. */
  private async send(rest: Record<string, unknown>) {
    const ask = () => post<Answer>('/api/reprise/skips', { media_version_id: this.edit.id, kind: this.kind, expected_revision: this.edit.view!.revision, ...rest });
    const was = this.from;
    try {
      return await ask();
    } catch (error) {
      if (troubleOf(error).status !== 409) throw error;
      await this.edit.refresh(null);
      if (!apart(this.from, was)) return ask();
      throw new Failed({ text: this.failed || 'This was changed somewhere else meanwhile.', status: 409 });
    }
  }

  /** What the server holds now, after this skip was saved, taken out or put back. */
  private take(said: Answer, scene = false) {
    const view = this.edit.view!;
    const { skip } = said;
    const others = view.skips.filter((s) => s.kind !== this.kind);
    this.edit.view = { ...view, revision: said.revision, skips: skip ? [...others, { ...skip, state: said.state, scene }] : others, questions: view.questions.filter((q) => q.kind !== this.kind) };
    answer(this.edit.id, this.kind);
    this.base = skip && { start_ms: skip.start_ms, end_ms: skip.end_ms };
    this.#start = skip?.start_ms ?? 0;
    this.#end = skip?.end_ms ?? 0;
    const { duration_ms } = view;
    this.scene = this.kind === 'credits' && !!skip && skip.end_ms < duration_ms && (scene || skip.end_ms > duration_ms - TAKEN_TO_THE_END_MS);
    this.short = null;
    this.adding = false;
    if (this.edit.kind === this.kind) this.open();
  }
  private finish(said: Answer, undone = false) {
    const undo = () =>
      void this.run(async () => {
        const back = await post<Answer>('/api/reprise/skips/undo', { undo: said.undo });
        (undone ? answer : unanswer)(this.edit.id, this.kind);
        // The answer names only a skip of his own, and Plex can have its own one back now.
        await this.edit.refresh(this).catch(() => this.take(back));
        this.finish(back, !undone);
      });
    this.done = { state: said.state, message: said.message, undo, undone };
  }
  /** Looks again once this is done: something else can have changed the other skip since the page was opened. */
  private after() {
    void this.edit.turn(() => this.edit.refresh(this, true)).catch(() => undefined);
  }

  /** Saves what is on the screen. True when the server holds exactly that. */
  save = () =>
    this.run(async () => {
      const sent = { start_ms: this.#start, end_ms: this.#end };
      const scene = this.scene && sent.end_ms < this.duration;
      const said = await this.send({ ...sent, ...(scene && { scene_follows: true }), ...(this.story === this.at && { chapter_says_story: true }) });
      this.take(said, scene);
      this.finish(said);
      this.after();
      return said.skip?.start_ms === sent.start_ms && said.skip.end_ms === sent.end_ms;
    });
  none = () =>
    this.run(async () => {
      const said = await this.send({ none: true });
      this.take(said);
      this.finish(said);
      this.after();
    });
  /** "A scene follows": the skip stops before it, where it ended before or else half a minute short. */
  sceneFollows = () => {
    const { duration } = this;
    this.scene = true;
    this.#end = this.short ?? Math.min(duration, Math.max(this.#start + 1000, duration - 30000));
  };
  /** He says whether a scene follows the credits, and that is all there was to ask. */
  sceneIs = (follows: boolean) => {
    this.scene = follows;
    this.unsure = { about: '', at: '' };
    if (!follows) this.#end = this.duration;
    return this.save();
  };
  /** He says whether to skip what the file's chapters call the story. */
  storyIs = (skipped: boolean) => {
    this.unsure = { about: '', at: '' };
    if (!skipped) return;
    this.story = this.at;
    return this.save();
  };

  /** His own skip was fine: the question goes, the skip stays. */
  keep = () =>
    this.run(async () => {
      const { kind } = this;
      const { id } = this.edit;
      const { undo } = await post<{ undo: unknown }>('/api/app/leave', { id, kind });
      answer(id, kind);
      await this.edit.refresh(this);
      const back = () =>
        void this.run(async () => {
          await post('/api/app/leave/undo', { id, undo });
          unanswer(id, kind);
          await this.edit.refresh(this);
        });
      this.done = { state: null, message: 'Yours stays.', undo: back };
    });

  /** Take back what Reprise did here by itself. */
  takeBack = (change: string) =>
    this.run(async () => {
      await post('/api/app/take-back', { id: change });
      await this.edit.refresh(this);
      this.done = { state: null, message: 'Taken back.', undo: null };
    });
}
