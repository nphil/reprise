<script lang="ts">
  import { get } from '../lib/api';
  import { Edit } from '../lib/edit.svelte';
  import { asking, clock, KIND, KINDS, long, place, toEnd } from '../lib/format';
  import { ahead, litFrom, stepFrom } from '../lib/pictures';
  import { asked, keep } from '../lib/questions.svelte';
  import { back, go } from '../lib/router.svelte';
  import type { Edge, Home, Kind } from '../lib/types';
  import Film from '../ui/Film.svelte';
  import Icon from '../ui/Icon.svelte';
  import Layer from '../ui/Layer.svelte';
  import Shot from '../ui/Shot.svelte';
  import TroubleBox from '../ui/Trouble.svelte';
  import Whole from '../ui/Whole.svelte';

  /** `change` is what Reprise did here by itself, when he comes to look at that. */
  let { id, kind, change }: { id: string; kind: Kind | null; change: string | null } = $props();
  // svelte-ignore state_referenced_locally
  const edit = new Edit(id, kind);
  const duration = $derived(edit.view?.duration_ms ?? 0);
  const word = $derived(KIND[edit.kind].toLowerCase());
  const closing = $derived(edit.kind === 'credits' && toEnd(edit.end, duration));
  const editing = $derived(!!edit.from || edit.adding);
  const q = $derived(edit.done ? null : edit.question);
  const next = $derived(asked.list.find((x) => x.episode.id !== id || x.kind !== edit.kind));
  let playing = $state(false);
  let clip = $state<'making' | 'here' | 'failed'>('making');
  const play = () => { clip = 'making'; playing = true; };
  let taken = $state(false);
  $effect(() => {
    void [edit.start, edit.end];
    const wait = setTimeout(edit.follow, 300);
    return () => clearTimeout(wait);
  });
  // Coming from an alert there is no list yet; the next question's pictures are fetched while he looks at this one.
  $effect(() => {
    if (!q || !edit.near[1]) return;
    if (next) void ahead(next.episode.id, [next]);
    else if (!asked.list.length) get<Home>('/api/app/home').then((h) => keep(h.questions), () => undefined);
  });
  const sheets = (i: 0 | 1) => [edit.near[i], edit.far[i]].filter((e): e is Edge => !!e);
  const name = (i: 0 | 1) => (i ? 'Story goes on' : 'Skip starts');
  const on = () => (next!.episode.id === id ? edit.show(next!.kind) : go(`/skip/${next!.episode.id}?kind=${next!.kind}`, true));
  // A skip that did not reach Plex goes there with the same button that saves one.
  const unsent = $derived(!edit.moved && !q && !!edit.view?.sending && edit.skip?.state === 'saved');
</script>

{#snippet end(i: 0 | 1)}
  {const at = $derived(i ? edit.end : edit.start)}
  {const near = $derived(edit.near[i])}
  {const last = $derived(stepFrom(near, at, -1))}
  {const seen = $derived(litFrom(near, i ? at : last, i ? 1 : -1))}
  <section class={['end', i ? 'after' : 'before']}>
    <h2>{name(i)}</h2>
    {#if i === 1 && closing}
      <div class="close"><b>Skips to the end</b><button class="btn" type="button" onclick={() => { edit.end = duration - 30000; edit.scene = true; }}>A scene follows</button></div>
    {:else}
      <div class="pair">
        <Shot {id} at={seen.at} sheets={sheets(i)} label={seen.black ? (i ? 'Black, then you see' : 'You see, then black') : 'You see'} />
        <Shot {id} at={i ? last : at} sheets={sheets(i)} label="Skipped" dim />
      </div>
      {#if i === 0}<Film bind:at={edit.start} min={0} max={edit.end - 1000} sheets={sheets(0)} name={name(0)} side="start" />
      {:else}<Film bind:at={edit.end} min={edit.start + 1000} max={duration} sheets={sheets(1)} name={name(1)} side="end" />{/if}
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
      {#each KINDS as k (k)}<button type="button" role="radio" aria-checked={edit.kind === k} onclick={() => edit.show(k)}>{KIND[k]}{#if edit.drafts[k]}<i class="dot" role="img" aria-label="not saved"></i>{/if}</button>{/each}
    </div>
  </header>

  {#if edit.lost}<TroubleBox trouble={{ text: edit.lost, status: 0 }} retry={() => edit.load(kind)} />
  {:else if edit.view && !editing}
    <section class="none"><Icon name="circle-dashed" /><h2>{edit.view.checked || edit.done ? `No ${word} skip here` : 'Not looked at yet'}</h2>{#if !edit.done}<button class="btn" type="button" onclick={edit.add}><Icon name="plus" />Add one</button>{/if}</section>
  {:else if edit.view}
    {#if q}<p class="asking"><b>{asking(q)}</b>{#if q.was} <span>Yours: {clock(q.was.start_ms)} to {toEnd(q.was.end_ms, duration) ? 'the end' : clock(q.was.end_ms)}</span>{/if}</p>{/if}
    <div class="ends">{@render end(0)}{@render end(1)}</div>
    <Whole bind:start={edit.start} bind:end={edit.end} {duration} kind={edit.kind} />
  {:else}<div class="ends" aria-busy="true" aria-label="Loading"><div class="shape tall"></div><div class="shape tall"></div></div>{/if}

  <footer class="do" aria-live="polite">
    {#if edit.failed}<p class="bad"><Icon name="triangle-alert" />{edit.failed}</p>
    {:else if edit.asked}<p class="query">{edit.asked === 'scene_follows' ? 'Does a scene follow the credits?' : 'The file calls part of this the story. Skip it anyway?'}</p>
    {:else if edit.done && !edit.moved}<p class={['ok', { later: edit.done.state === 'waiting' }]}><Icon name={edit.done.state === 'waiting' ? 'clock' : 'circle-check'} />{edit.done.message}</p>
    {:else if !edit.moved && edit.skip?.state === 'waiting' && !q}<p class="ok later"><Icon name="clock" />Goes to Plex as soon as it can</p>
    {:else}<p class="len">{editing && edit.view ? `Skips ${long(edit.end - edit.start)}` : ''}</p>{/if}
    {#if editing && edit.view}<button class="btn play" type="button" onclick={play}><Icon name="play" />Play</button>{/if}
    <div class="keys">
      {#if edit.asked === 'scene_follows'}
        <button class="btn" type="button" disabled={edit.busy} onclick={() => edit.sceneIs(false)}>No, skip to the end</button>
        <button class="btn primary" type="button" disabled={edit.busy} onclick={() => edit.sceneIs(true)}>Yes, stop there</button>
      {:else if edit.asked}
        <button class="btn" type="button" disabled={edit.busy} onclick={() => edit.storyIs(false)}>No</button>
        <button class="btn primary" type="button" disabled={edit.busy} onclick={() => edit.storyIs(true)}>Skip it anyway</button>
      {:else if edit.done && !(editing && edit.moved)}
        {#if edit.done.undo}<button class="btn" type="button" disabled={edit.busy} onclick={edit.done.undo}><Icon name={edit.done.undone ? 'redo-2' : 'undo-2'} />{edit.done.undone ? 'Redo' : 'Undo'}</button>{/if}
        {#if next}<button class="btn primary" type="button" onclick={on}>Next question</button>{:else}<button class="btn primary" type="button" onclick={() => back('/')}>Done</button>{/if}
      {:else if edit.view}
        {#if q?.asks === 'change' && !edit.moved}<button class="btn" type="button" disabled={edit.busy} onclick={edit.leave}>Keep mine</button>
        {:else if change && !taken && !edit.moved}<button class="btn" type="button" disabled={edit.busy} onclick={async () => { await edit.takeBack(change); taken = !edit.failed; }}><Icon name="undo-2" />Undo this</button>
        {:else if edit.from}<button class="btn" type="button" disabled={edit.busy} onclick={edit.none}>No {word}</button>{/if}
        {#if editing}<button class="btn primary" type="button" disabled={edit.busy || !(edit.moved || q || unsent)} aria-busy={edit.busy} onclick={edit.save}>{edit.busy ? 'Saving' : q && !edit.moved ? (q.asks === 'change' ? 'Use this' : "Yes, that's right") : unsent ? 'Send to Plex' : edit.moved && Object.keys(edit.drafts).some((k) => k !== edit.kind) ? 'Save both' : 'Save'}</button>{/if}
      {/if}
    </div>
  </footer>
</div>

{#if playing}
  <Layer title="How it plays" close={() => (playing = false)}>
    <!-- svelte-ignore a11y_media_has_caption, a11y_autoplay -->
    <video class="clip" autoplay controls playsinline src="/api/reprise/media/{id}/jump-preview?start_ms={Math.round(edit.start)}&end_ms={Math.round(edit.end)}" onloadeddata={() => (clip = 'here')} onerror={() => (clip = 'failed')}></video>
    <p role="status">{#if clip === 'failed'}<Icon name="triangle-alert" class="warn" />This could not be played.{:else if clip === 'making'}<Icon name="refresh-cw" class="busy" />Making the clip{:else}<Icon name="check" />It jumps from {clock(edit.start)} to {closing ? 'the end' : clock(edit.end)}{/if}</p>
  </Layer>
{/if}
