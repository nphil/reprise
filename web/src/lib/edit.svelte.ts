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
  done = $state<{ state: Answer['state'] | null; message: string; undo: (() => Promise<void>) | null } | null>(null);
  /** He is putting in a skip that was not there. */
  adding = $state(false);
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

  load = async (kind: Kind | null) => {
    this.lost = '';
    try {
      this.view = await get<EpisodePage>(`/api/app/episode/${encodeURIComponent(this.id)}`);
      this.show(kind ?? this.view.questions[0]?.kind ?? KINDS.find((k) => this.view!.skips.some((s) => s.kind === k)) ?? 'intro');
    } catch (error) {
      this.lost = troubleOf(error).text;
    }
  };

  show = (kind: Kind) => {
    this.kind = kind;
    this.done = null;
    this.failed = '';
    this.adding = false;
    this.near = [null, null];
    this.far = [null, null];
    this.back();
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
      if (times?.length && (at < times[0]! + 500 || at > times.at(-1)! - 500) && Math.abs(at - this.asked[i]) > 500) this.look(i);
    }
  };

  private asked: Two<number> = [0, 0];
  private look(i: 0 | 1) {
    const at = i ? this.end : this.start;
    const { kind } = this;
    this.asked[i] = at;
    const put = (which: 'near' | 'far') => (found: Edge) => {
      if (this.kind !== kind || this.asked[i] !== at) return;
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
      this.failed = troubleOf(error).text;
    }
    this.busy = false;
  }
  private take(said: Answer) {
    const { skip } = said;
    const { kind } = this;
    const view = this.view!;
    const others = view.skips.filter((s) => s.kind !== kind);
    this.view = { ...view, revision: said.revision, skips: skip ? [...others, { ...skip, state: said.state }] : others, questions: view.questions.filter((q) => q.kind !== kind) };
    if (skip) {
      this.start = skip.start_ms;
      this.end = skip.end_ms;
    }
    this.adding = false;
    answer(this.id, kind);
    this.done = { state: said.state, message: said.message, undo: () => this.ask(async () => this.take(await post<Answer>('/api/reprise/skips/undo', { undo: said.undo }))) };
  }

  save = () =>
    this.ask(async () =>
      this.take(
        await post<Answer>('/api/reprise/skips', {
          media_version_id: this.id,
          kind: this.kind,
          start_ms: Math.round(this.start),
          end_ms: Math.round(this.end),
          // He saw the picture the story goes on with: the credits end there, not at the end of the file.
          scene_follows: this.kind === 'credits' && !toEnd(this.end, this.view!.duration_ms),
          expected_revision: this.view!.revision,
        }),
      ),
    );
  none = () => this.ask(async () => this.take(await post<Answer>('/api/reprise/skips', { media_version_id: this.id, kind: this.kind, none: true, expected_revision: this.view!.revision })));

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
