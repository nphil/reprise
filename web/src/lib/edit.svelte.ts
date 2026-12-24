import { get, post, troubleOf } from './api';
import { KINDS, toEnd } from './format';
import { edge } from './pictures';
import { answer, unanswer } from './questions.svelte';
import type { Answer, Edge, EpisodePage, Kind, Span } from './types';

type Two<T> = [T, T];

/** One skip under his hands: what it is, where he moved it, and what became of it. */
export class Edit {
  view = $state<EpisodePage | null>(null);
  /** Around each end: every picture close by, and a rough row further out. */
  near = $state.raw<Two<Edge | null>>([null, null]);
  far = $state.raw<Two<Edge | null>>([null, null]);
  kind = $state<Kind>('intro');
  start = $state(0);
  end = $state(0);
  busy = $state(false);
  failed = $state('');
  /** The page itself did not load. */
  lost = $state('');
  done = $state<{ state: Answer['state'] | null; message: string; undo: (() => Promise<void>) | null; undone?: boolean } | null>(null);
  /** He is putting in a skip that was not there. */
  adding = $state(false);
  /** He said a scene follows the credits. */
  scene = $state(false);
  /** The skip he said to take although the file's chapters call part of it the story. */
  private story = $state('');
  /** What only he knows about the skip as it stands, by the name its answer is sent under. */
  private unsure = $state({ about: '', at: '' });
  /** What he moved on the other one and has not saved; one tap saves both. */
  drafts = $state<Partial<Record<Kind, Span>>>({});
  readonly id: string;

  constructor(id: string, kind: Kind | null) {
    this.id = id;
    void this.load(kind);
  }

  get skip() {
    return this.view?.skips.find((s) => s.kind === this.kind) ?? null;
  }
  get question() {
    return this.view?.questions.find((q) => q.kind === this.kind) ?? null;
  }
  /** Where it stands before he touches it: what he is asked about, or what is there. */
  get from(): Span | null {
    return this.question ?? this.skip;
  }
  get moved() {
    const s = this.from;
    return !s || s.start_ms !== this.start || s.end_ms !== this.end;
  }

  private get at() {
    return `${this.kind} ${Math.round(this.start)} ${Math.round(this.end)}`;
  }
  /** What he has to answer before this can be saved. */
  get asked() {
    return this.unsure.at === this.at ? this.unsure.about : '';
  }

  load = async (kind: Kind | null) => {
    this.lost = '';
    this.start = this.end = 0;
    this.drafts = {};
    try {
      this.view = await get<EpisodePage>(`/api/app/episode/${encodeURIComponent(this.id)}`);
      this.show(kind ?? this.view.questions[0]?.kind ?? KINDS.find((k) => this.view!.skips.some((s) => s.kind === k)) ?? 'intro');
    } catch (error) {
      this.lost = troubleOf(error).text;
    }
  };

  show = (kind: Kind) => {
    const { [this.kind]: _, ...drafts } = this.drafts;
    this.drafts = this.moved && this.end > this.start ? { ...drafts, [this.kind]: { start_ms: this.start, end_ms: this.end } } : drafts;
    this.kind = kind;
    this.scene = false;
    this.unsure.at = '';
    this.done = null;
    this.failed = '';
    this.adding = false;
    this.near = [null, null];
    this.far = [null, null];
    const mine = this.drafts[kind];
    if (!mine) return this.back();
    this.adding = !this.from;
    this.start = mine.start_ms;
    this.end = mine.end_ms;
    this.look(0);
    this.look(1);
  };
  /** To where it stood. */
  back = () => {
    const s = this.from;
    if (!s) return;
    this.start = s.start_ms;
    this.end = s.end_ms;
    this.look(0);
    this.look(1);
  };

  add = () => {
    const { duration_ms } = this.view!;
    this.adding = true;
    this.scene = false;
    this.unsure.at = '';
    this.done = null;
    [this.start, this.end] = this.kind === 'intro' ? [0, Math.min(90000, duration_ms)] : [Math.max(0, duration_ms - 90000), duration_ms];
    this.look(0);
    this.look(1);
  };

  /** After a big move the pictures around the new place are fetched, for that end alone. */
  follow = () => {
    for (const i of [0, 1] as const) {
      const at = i ? this.end : this.start;
      const times = this.near[i]?.times;
      if (times?.length && (at < times[0]! + 500 || at > times.at(-1)! - 500) && Math.abs(at - this.looked[i]) > 500) this.look(i);
    }
  };

  private looked: Two<number> = [0, 0];
  private look(i: 0 | 1) {
    const at = i ? this.end : this.start;
    const { kind } = this;
    this.looked[i] = at;
    const put = (which: 'near' | 'far') => (found: Edge) => {
      if (this.kind !== kind || this.looked[i] !== at) return;
      const both: Two<Edge | null> = [...this[which]];
      both[i] = found;
      this[which] = both;
    };
    const none = () => undefined; // the sharp pictures still come, and every button works without the strip
    void edge(this.id, at).then(put('near'), none).then(() => edge(this.id, at, true)).then(put('far'), none);
  }

  private async ask(work: () => Promise<void>) {
    this.busy = true;
    this.failed = '';
    try {
      await work();
    } catch (error) {
      const trouble = troubleOf(error);
      if (trouble.ask === 'scene_follows' || trouble.ask === 'chapter_says_story') this.unsure = { about: trouble.ask, at: this.at };
      else this.failed = trouble.text;
    }
    this.busy = false;
  }
  /** What the server holds now, after `kind` changed. */
  private take(kind: Kind, said: Answer) {
    const { skip } = said;
    const view = this.view!;
    const others = view.skips.filter((s) => s.kind !== kind);
    this.view = { ...view, revision: said.revision, skips: skip ? [...others, { ...skip, state: said.state }] : others, questions: view.questions.filter((q) => q.kind !== kind) };
    const { [kind]: _, ...drafts } = this.drafts;
    this.drafts = drafts;
    answer(this.id, kind);
    if (kind !== this.kind) return;
    if (skip) {
      this.start = skip.start_ms;
      this.end = skip.end_ms;
    }
    this.adding = false;
  }
  private finish(kinds: Kind[], said: Answer[], undone = false) {
    const last = said.at(-1)!;
    const undo = () =>
      this.ask(async () => {
        const back: Answer[] = [];
        for (const [i, a] of said.entries()) {
          back.push(await post<Answer>('/api/reprise/skips/undo', { undo: a.undo }));
          this.take(kinds[i]!, back[i]!);
        }
        this.finish(kinds, back, !undone);
      });
    this.done = { state: last.state, message: last.message, undo, undone };
  }
  private put = (kind: Kind, rest: Record<string, unknown>) =>
    post<Answer>('/api/reprise/skips', { media_version_id: this.id, kind, expected_revision: this.view!.revision, ...rest });

  save = () =>
    this.ask(async () => {
      const now = this.kind;
      const other = KINDS.find((k) => k !== now && this.drafts[k]);
      const scene = now === 'credits' && this.scene && !toEnd(this.end, this.view!.duration_ms);
      const said = [await this.put(now, { start_ms: Math.round(this.start), end_ms: Math.round(this.end), ...(scene && { scene_follows: true }), ...(this.story === this.at && { chapter_says_story: true }) })];
      this.take(now, said[0]!);
      this.finish([now], said);
      if (!other) return;
      const { start_ms, end_ms } = this.drafts[other]!;
      try {
        said.push(await this.put(other, { start_ms: Math.round(start_ms), end_ms: Math.round(end_ms) }));
      } catch (error) {
        this.show(other); // it was not taken: he sees it, and why
        throw error;
      }
      this.take(other, said[1]!);
      this.finish([now, other], said);
    });
  none = () =>
    this.ask(async () => {
      const said = await this.put(this.kind, { none: true });
      this.take(this.kind, said);
      this.finish([this.kind], [said]);
    });
  /** He says whether a scene follows the credits, and that is all there was to ask. */
  sceneIs = (follows: boolean) => {
    this.scene = follows;
    this.unsure.at = '';
    if (!follows) this.end = this.view!.duration_ms;
    return this.save();
  };
  /** He says whether to skip what the file's chapters call the story. */
  storyIs = (skipped: boolean) => {
    this.unsure.at = '';
    if (!skipped) return;
    this.story = this.at;
    return this.save();
  };

  /** His own skip was fine: the question goes, the skip stays. */
  leave = () =>
    this.ask(async () => {
      const { id, kind } = this;
      const { undo } = await post<{ undo: unknown }>('/api/app/leave', { id, kind });
      const view = this.view!;
      this.view = { ...view, questions: view.questions.filter((q) => q.kind !== kind) };
      answer(id, kind);
      this.back();
      this.done = {
        state: null,
        message: 'Yours stays.',
        undo: () =>
          this.ask(async () => {
            await post('/api/app/leave/undo', { id, undo });
            unanswer(id, kind);
            await this.load(kind);
          }),
      };
    });

  /** Take back what Reprise did here by itself. */
  takeBack = (change: string) =>
    this.ask(async () => {
      await post('/api/app/take-back', { id: change });
      await this.load(this.kind);
      this.done = { state: null, message: 'Taken back.', undo: null };
    });
}
