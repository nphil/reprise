<script lang="ts">
  import { get } from '../lib/api';
  import { Edit, type Side } from '../lib/edit.svelte';
  import { asking, clock, KIND, KINDS, long, place, toEnd } from '../lib/format';
  import { ahead, litFrom, stepFrom } from '../lib/pictures';
  import { asked, keep } from '../lib/questions.svelte';
  import { back, go, guardLeaving, underpin } from '../lib/router.svelte';
  import type { Edge, Home, Kind } from '../lib/types';
  import Film from '../ui/Film.svelte';
  import Icon from '../ui/Icon.svelte';
  import Layer from '../ui/Layer.svelte';
  import Shot from '../ui/Shot.svelte';
  import TroubleBox from '../ui/Trouble.svelte';
  import Clip from '../ui/Clip.svelte';
  import Whole from '../ui/Whole.svelte';

  /** `change` is what Reprise did here by itself, when he comes to look at that. */
  let { id, kind, change }: { id: string; kind: Kind | null; change: string | null } = $props();
  // svelte-ignore state_referenced_locally
  const edit = new Edit(id, kind);
  const side = $derived(edit.side);
  const duration = $derived(edit.view?.duration_ms ?? 0);
  const word = $derived(KIND[edit.kind].toLowerCase());
  const q = $derived(side.done ? null : side.question);
  const next = $derived(asked.list.find((x) => x.episode.id !== id || x.kind !== edit.kind));
  let playing = $state(false);
  const play = () => { playing = true; };
  let taken = $state(false);
  $effect(() => {
    const shown = side;
    void [shown.start, shown.end];
    const wait = setTimeout(shown.follow, 300);
    return () => clearTimeout(wait);
  });
  // Coming from an alert there is no list yet; the next question's pictures are fetched while he looks at this one.
  $effect(() => {
    if (!q || !side.near[1]) return;
    if (next) void ahead(next.episode.id, [next]);
    else if (!asked.list.length) get<Home>('/api/app/home').then((h) => keep(h.questions), () => undefined);
  });
  const sheets = (i: 0 | 1) => [side.near[i], side.far[i]].filter((e): e is Edge => !!e);
  const name = (i: 0 | 1) => (i ? 'Story goes on' : 'Skip starts');
  const on = () => (next!.episode.id === id ? edit.show(next!.kind) : go(`/skip/${next!.episode.id}?kind=${next!.kind}`, true));
  // A skip that did not reach Plex goes there with the same button that saves one.
  const unsent = $derived(!side.dirty && !q && !!edit.view?.sending && side.skip?.state === 'saved');

  /** The skip he is asked about before he leaves, and where he was going. */
  let leaving = $state.raw<{ side: Side; go: () => void } | null>(null);
  let choice: 'save' | 'drop' | null = null;
  /** Something is being saved for someone who is leaving. */
  let waiting = $state(false);
  /** He goes now, whatever the server still has to say. */
  let free = false;
  const atStake = () => !free && KINDS.some((k) => edit.sides[k].dirty || edit.sides[k].busy);
  const holding = $derived(atStake());
  $effect(() => guardLeaving(atStake, leave));
  $effect(() => {
    if (holding) underpin();
  });
  /** What is under way finishes first, and going back once more does not wait for it; then each unsaved skip is asked
   * about, one after the other. */
  async function leave(to: () => void) {
    if (leaving) return;
    if (waiting) {
      free = true;
      return to();
    }
    waiting = true;
    for (const k of KINDS) {
      const s = edit.sides[k];
      const held = !s.busy || (await s.pending);
      if (free) return;
      if (!held) {
        waiting = false;
        return edit.show(k); // refused: he sees it, and why
      }
    }
    waiting = false;
    ask(to);
  }
  function ask(to: () => void) {
    const unsaved = [side, edit.sides.intro, edit.sides.credits].find((s) => s.dirty);
    if (!unsaved) return to();
    edit.show(unsaved.kind);
    choice = null;
    leaving = { side: unsaved, go: to };
  }
  function choose(what: 'save' | 'drop') {
    choice = what;
    history.back();
  }
  /** The question was closed: with nothing chosen he stays. */
  async function answered() {
    const { side: about, go: to } = leaving!;
    leaving = null;
    if (!choice) return;
    if (choice === 'drop') about.reset();
    else {
      waiting = true;
      const held = await about.save();
      waiting = false;
      if (free || !held) return;
    }
    ask(to);
  }
</script>

{#snippet end(i: 0 | 1)}
  {const at = $derived(i ? side.end : side.start)}
  {const near = $derived(side.near[i])}
  {const last = $derived(stepFrom(near, at, -1))}
  {const seen = $derived(litFrom(near, i ? at : last, i ? 1 : -1))}
  <section class={['end', i ? 'after' : 'before']}>
    <h2>{name(i)}</h2>
    {#if i === 1 && side.closing}
      <div class="close"><b>Skips to the end</b><button class="btn" type="button" onclick={side.sceneFollows}>A scene follows</button></div>
    {:else}
      <div class="pair">
        <Shot {id} at={seen.at} sheets={sheets(i)} blank={side.blank[i]} label={seen.black ? (i ? 'Black, then you see' : 'You see, then black') : 'You see'} />
        <Shot {id} at={i ? last : at} sheets={sheets(i)} blank={side.blank[i]} label="Skipped" dim />
      </div>
      {#if i === 0}<Film bind:at={side.start} min={0} max={side.end - 1000} sheets={sheets(0)} blank={side.blank[0]} name={name(0)} side="start" />
      {:else}<Film bind:at={side.end} min={side.start + 1000} max={duration} sheets={sheets(1)} blank={side.blank[1]} name={name(1)} side="end" />{/if}
    {/if}
  </section>
{/snippet}

<div class="editor">
  <header class="top">
    <button class="icon" type="button" aria-label="Back" onclick={() => back('/')}><Icon name="chevron-left" /></button>
    <div class="t">
      <h1>{edit.view?.show ?? ''}</h1>
      <small>{edit.view ? place(edit.view) : ''}{#if edit.view?.title}<span class="wide">, {edit.view.title}</span>{/if}</small>
    </div>
    <div class="tray" role="radiogroup" aria-label="Which skip">
      {#each KINDS as k (k)}<button type="button" role="radio" aria-checked={edit.kind === k} onclick={() => edit.show(k)}>{KIND[k]}{#if edit.sides[k].dirty}<i class="dot" role="img" aria-label="not saved"></i>{/if}</button>{/each}
    </div>
  </header>

  {#if edit.lost}<TroubleBox trouble={{ text: edit.lost, status: 0 }} retry={() => edit.load(kind)} />
  {:else if edit.view && !side.editing}
    <section class="none"><Icon name="circle-dashed" /><h2>{edit.view.checked || side.done ? `No ${word} skip here` : 'Not looked at yet'}</h2>{#if !side.done}<button class="btn" type="button" disabled={side.busy} onclick={side.add}><Icon name="plus" />Add one</button>{/if}</section>
  {:else if edit.view}
    {#if q}<p class="asking"><b>{asking(q)}</b>{#if q.was} <span>Yours: {clock(q.was.start_ms)} to {toEnd(q.was.end_ms, duration) ? 'the end' : clock(q.was.end_ms)}</span>{/if}</p>{/if}
    <div class="ends" inert={side.busy}>{@render end(0)}{@render end(1)}</div>
    <Whole bind:start={side.start} bind:end={side.end} {duration} kind={edit.kind} inert={side.busy} />
  {:else}<div class="ends" aria-busy="true" aria-label="Loading"><div class="shape tall"></div><div class="shape tall"></div></div>{/if}

  <footer class="do" aria-live="polite">
    {#if side.failed}<p class="bad"><Icon name="triangle-alert" />{side.failed}</p>
    {:else if side.asked}<p class="query">{side.asked === 'scene_follows' ? 'Does a scene follow the credits?' : 'The file calls part of this the story. Skip it anyway?'}</p>
    {:else if waiting}<p class="len">Saving, then back</p>
    {:else if side.done && !side.dirty}<p class={['ok', { later: side.done.state === 'waiting' }]}><Icon name={side.done.state === 'waiting' ? 'clock' : 'circle-check'} />{side.done.message}</p>
    {:else if !side.dirty && side.skip?.state === 'waiting' && !q}<p class="ok later"><Icon name="clock" />Goes to Plex as soon as it can</p>
    {:else}<p class="len">{side.editing && edit.view ? `Skips ${long(side.end - side.start)}` : ''}</p>{/if}
    {#if side.editing && edit.view}<button class="btn play" type="button" onclick={play}><Icon name="play" />Play</button>{/if}
    <div class="keys">
      {#if side.asked === 'scene_follows'}
        <button class="btn" type="button" disabled={side.busy} onclick={() => side.sceneIs(false)}>No, skip to the end</button>
        <button class="btn primary" type="button" disabled={side.busy} onclick={() => side.sceneIs(true)}>Yes, stop there</button>
      {:else if side.asked}
        <button class="btn" type="button" disabled={side.busy} onclick={() => side.storyIs(false)}>No</button>
        <button class="btn primary" type="button" disabled={side.busy} onclick={() => side.storyIs(true)}>Skip it anyway</button>
      {:else if side.done && !(side.editing && side.dirty)}
        {#if side.done.undo}<button class="btn" type="button" disabled={side.busy} onclick={side.done.undo}><Icon name={side.done.undone ? 'redo-2' : 'undo-2'} />{side.done.undone ? 'Redo' : 'Undo'}</button>{/if}
        {#if next}<button class="btn primary" type="button" onclick={on}>Next question</button>{:else}<button class="btn primary" type="button" onclick={() => back('/')}>Done</button>{/if}
      {:else if edit.view}
        {#if q?.asks === 'change' && !side.dirty}<button class="btn" type="button" disabled={side.busy} onclick={side.keep}>Keep mine</button>
        {:else if change && !taken && !side.dirty}<button class="btn" type="button" disabled={side.busy} onclick={async () => (taken = await side.takeBack(change))}><Icon name="undo-2" />Undo this</button>
        {:else if side.from}<button class="btn" type="button" disabled={side.busy} onclick={side.none}>No {word}</button>{/if}
        {#if side.editing}<button class="btn primary" type="button" disabled={side.busy || !(side.dirty || q || unsent)} aria-busy={side.busy} onclick={side.save}>{side.busy ? 'Saving' : q && !side.dirty ? (q.asks === 'change' ? 'Use this' : "Yes, that's right") : unsent ? 'Send to Plex' : 'Save'}</button>{/if}
      {/if}
    </div>
  </footer>
</div>

{#if playing}
  <Layer title="How it plays" close={() => (playing = false)}>
    <Clip src="/api/reprise/media/{id}/jump-preview?start_ms={side.start}&end_ms={side.end}">It jumps from {clock(side.start)} to {side.closing ? 'the end' : clock(side.end)}</Clip>
  </Layer>
{/if}
{#if leaving}
  {#key leaving}
    <Layer title={leaving.side.kind === 'intro' ? 'Save this intro?' : 'Save these credits?'} close={answered}>
      <div class="keys"><button class="btn" type="button" onclick={() => choose('drop')}>Don't save</button><button class="btn primary" type="button" onclick={() => choose('save')}>Save</button></div>
    </Layer>
  {/key}
{/if}
