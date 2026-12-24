import { get, post, troubleOf } from './api';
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

/** The episode he is working on: its intro and its credits, each complete on its own, and which of them is shown. */
export class Edit {
  view = $state<EpisodePage | null>(null);
  kind = $state<Kind>('intro');
  /** The page itself did not load. */
  lost = $state('');
  readonly id: string;
  readonly sides: Record<Kind, Side>;
  /** One request at a time: the server makes one change to an episode after the other. */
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

  /** Reads the episode again after something became of `acting`, which looks after itself. The other skip follows what
   * the server holds, unless its own answer is still on its way. */
  reread = async (acting: Side) => {
    this.view = await this.fetch();
    for (const k of KINDS) if (this.sides[k] !== acting && !this.sides[k].busy) this.sides[k].catchUp();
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
  /** The server's name for the answer of his that is shown here. A change is made on top of that answer or refused, so
   * one he has not seen is never replaced. */
  private seen = '';
  /** The skip or question this shows, as the server gave it. */
  private given: string | null = null;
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
  /** The ends whose pictures did not come. */
  blank = $state.raw<Two<boolean>>([false, false]);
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

  /** Back to what the server holds, with nothing said about it. */
  reset() {
    const { duration, question } = this;
    let span: Span | null = question ?? this.skip;
    this.seen = this.edit.view!.seen[this.kind];
    this.given = spot(span);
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

  /** The episode was read again: this shows what the server holds, or he is told when it is not what he started from. */
  catchUp() {
    const replaced = this.seen !== this.edit.view!.seen[this.kind];
    if (this.dirty) {
      if (replaced) this.overtaken();
    } else if (replaced || this.given !== spot(this.from)) this.reset();
  }
  /** His answer was changed on another page. What he moved here stays, and Save then means it; with nothing moved he sees
   * how it is now. */
  private overtaken() {
    const { from, dirty } = this;
    if (!dirty) {
      this.reset();
      this.failed = 'This was changed somewhere else meanwhile. This is how it is now.';
      return;
    }
    this.seen = this.edit.view!.seen[this.kind];
    this.given = spot(from);
    this.base = from && { start_ms: from.start_ms, end_ms: from.end_ms };
    this.adding = !from;
    this.failed = 'This was changed somewhere else meanwhile. Save puts yours in its place.';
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
    const here = () => this.looked === looked && looked[i] === at;
    const put = (which: 'near' | 'far') => (found: Edge) => {
      if (here()) this[which] = i ? [this[which][0], found] : [found, this[which][1]];
    };
    const blank = (it: boolean) => (this.blank = i ? [this.blank[0], it] : [it, this.blank[1]]);
    blank(false);
    void edge(this.edit.id, at).then(
      (found) => {
        put('near')(found);
        void edge(this.edit.id, at, true).then(put('far'), () => undefined); // nothing is missed without these
      },
      () => here() && blank(true), // the sharp ones may still come, and every button works
    );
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
        async (error: unknown) => {
          const trouble = troubleOf(error);
          if (trouble.ask === 'scene_follows' || trouble.ask === 'chapter_says_story') this.unsure = { about: trouble.ask, at: this.at };
          else if (trouble.code !== 'changed') this.failed = trouble.text;
          else
            await this.edit.turn(() => this.edit.reread(this)).then(
              () => this.overtaken(),
              () => (this.failed = trouble.text),
            );
          return false;
        },
      )
      .finally(() => (this.busy = false));
    return this.pending;
  }

  /** What is sent is what he saw when he tapped, on top of the answer shown then, however long it waits for its turn. */
  private send(rest: Record<string, unknown>) {
    const body = { media_version_id: this.edit.id, kind: this.kind, seen: this.seen, ...rest };
    return () => post<Answer>('/api/reprise/skips', body);
  }

  /** What the server holds now, after this skip was saved, taken out or put back. */
  private take(said: Answer, scene = false) {
    const view = this.edit.view!;
    const { skip } = said;
    const others = view.skips.filter((s) => s.kind !== this.kind);
    this.edit.view = { ...view, skips: skip ? [...others, { ...skip, state: said.state, scene }] : others, questions: view.questions.filter((q) => q.kind !== this.kind), seen: { ...view.seen, [this.kind]: said.seen } };
    answer(this.edit.id, this.kind);
    this.seen = said.seen;
    this.given = spot(skip);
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
        await this.edit.reread(this).then(
          () => this.reset(),
          () => this.take(back),
        );
        this.finish(undone && back.state === 'in_plex' ? { ...back, message: 'Your change is back.' } : back, !undone);
      });
    this.done = { state: said.state, message: said.message, undo, undone };
  }

  /** Saves what is on the screen. True when the server holds exactly that. */
  save = () => {
    const sent = { start_ms: this.#start, end_ms: this.#end };
    const scene = this.scene && sent.end_ms < this.duration;
    const send = this.send({ ...sent, ...(scene && { scene_follows: true }), ...(this.story === this.at && { chapter_says_story: true }) });
    return this.run(async () => {
      const said = await send();
      this.take(said, scene);
      this.finish(said);
      return said.skip?.start_ms === sent.start_ms && said.skip.end_ms === sent.end_ms;
    });
  };
  none = () => {
    const send = this.send({ none: true });
    return this.run(async () => {
      const said = await send();
      this.take(said);
      this.finish(said);
    });
  };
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
  keep = () => {
    const { kind, seen } = this;
    const { id } = this.edit;
    const { start_ms, end_ms } = this.question!;
    return this.run(async () => {
      const { undo } = await post<{ undo: unknown }>('/api/app/leave', { id, kind, start_ms, end_ms, seen });
      answer(id, kind);
      await this.edit.reread(this);
      this.reset();
      const back = () =>
        void this.run(async () => {
          await post('/api/app/leave/undo', { id, undo });
          unanswer(id, kind);
          await this.edit.reread(this);
          this.reset();
        });
      this.done = { state: null, message: 'Yours stays.', undo: back };
    });
  };

  /** Take back what Reprise did here by itself. */
  takeBack = (change: string) =>
    this.run(async () => {
      await post('/api/app/take-back', { id: change });
      await this.edit.reread(this);
      this.reset();
      this.done = { state: null, message: 'Taken back.', undo: null };
    });
}
