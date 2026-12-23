import { get, post, troubleOf } from './api';
import { KINDS } from './format';
import type { Answer, Edges, Kind, SkipView } from './types';

/** One skip under his hands: what it is, where he moved it, and what became of it. */
export class Edit {
  view = $state<SkipView | null>(null);
  edges = $state.raw<Edges | null>(null);
  kind = $state<Kind>('intro');
  start = $state(0);
  end = $state(0);
  busy = $state(false);
  failed = $state('');
  done = $state<Answer | null>(null);
  /** He is putting in a skip that was not there. */
  adding = $state(false);
  readonly id: string;

  constructor(id: string, kind: Kind | null) {
    this.id = id;
    if (kind) this.kind = kind;
    void this.load(kind);
  }

  get skip() {
    return this.view?.skips.find((s) => s.kind === this.kind) ?? null;
  }
  get moved() {
    const s = this.skip;
    return !s || s.start_ms !== this.start || s.end_ms !== this.end;
  }
  get asked() {
    return this.skip?.state === 'question';
  }

  private async load(kind: Kind | null) {
    this.failed = '';
    try {
      this.view = await get<SkipView>(`/api/reprise/skips?media_version_id=${encodeURIComponent(this.id)}`);
      this.show(kind ?? this.view.skips.find((s) => s.state === 'question')?.kind ?? KINDS.find((k) => this.view!.skips.some((s) => s.kind === k)) ?? 'intro');
    } catch (error) {
      this.failed = troubleOf(error).text;
    }
  }

  show(kind: Kind) {
    this.kind = kind;
    this.done = null;
    this.edges = null;
    this.adding = false;
    const s = this.skip;
    if (!s) return;
    this.start = s.start_ms;
    this.end = s.end_ms;
    void this.pictures();
  }

  add = () => {
    const { duration_ms } = this.view!.episode;
    this.adding = true;
    this.done = null;
    [this.start, this.end] = this.kind === 'intro' ? [0, Math.min(90000, duration_ms)] : [Math.max(0, duration_ms - 90000), duration_ms];
    void this.pictures();
  };

  private fetched = [0, 0];
  /** After a big move the pictures around the new place are fetched. */
  follow() {
    const far = ([this.start, this.end] as const).some((t, i) => {
      const near = this.edges?.near[i]?.times;
      return near && Math.abs(t - this.fetched[i]!) > 1000 && (!near.length || t < near[0]! + 500 || t > near.at(-1)! - 500);
    });
    if (far) void this.pictures();
  }

  private async pictures() {
    const { kind, start, end } = this;
    this.fetched = [start, end];
    try {
      const edges = await get<Edges>(`/api/app/edges/${encodeURIComponent(this.id)}?start_ms=${start}&end_ms=${end}`);
      if (this.kind === kind && this.fetched[0] === start && this.fetched[1] === end) this.edges = edges;
    } catch {
      this.edges = null;
    }
  }

  private async ask(path: string, body: unknown) {
    this.busy = true;
    this.failed = '';
    try {
      const answer = await post<Answer>(path, body);
      const { skip } = answer;
      const others = this.view!.skips.filter((s) => s.kind !== this.kind);
      this.view = { ...this.view!, revision: answer.revision, skips: skip ? [...others, { ...skip, set_by: 'you', state: answer.state }] : others };
      if (skip) {
        this.start = skip.start_ms;
        this.end = skip.end_ms;
      }
      this.done = answer;
      this.adding = false;
    } catch (error) {
      this.failed = troubleOf(error).text;
    }
    this.busy = false;
  }
  save = () =>
    this.ask('/api/reprise/skips', {
      media_version_id: this.id,
      kind: this.kind,
      start_ms: Math.round(this.start),
      end_ms: Math.round(this.end),
      // He placed the end himself, looking at the pictures: it stays where he put it.
      scene_follows: this.end !== this.skip?.end_ms && this.end < this.view!.episode.duration_ms,
      expected_revision: this.view!.revision,
    });
  none = () => this.ask('/api/reprise/skips', { media_version_id: this.id, kind: this.kind, none: true });
  undo = () => this.ask('/api/reprise/skips/undo', { undo: this.done!.undo });
}
