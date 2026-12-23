<script lang="ts">
  import { Edit } from '../lib/edit.svelte';
  import { clock, KIND, KINDS, long, place, toEnd } from '../lib/format';
  import { litFrom } from '../lib/pictures';
  import { back } from '../lib/router.svelte';
  import type { Kind } from '../lib/types';
  import Film from '../ui/Film.svelte';
  import Icon from '../ui/Icon.svelte';
  import Shot from '../ui/Shot.svelte';
  import Whole from '../ui/Whole.svelte';

  let { id, kind, layout = 'a' }: { id: string; kind: Kind | null; layout?: string } = $props();
  // svelte-ignore state_referenced_locally
  const edit = new Edit(id, kind);
  const duration = $derived(edit.view?.episode.duration_ms ?? 0);
  const word = $derived(KIND[edit.kind].toLowerCase());
  const closing = $derived(edit.kind === 'credits' && toEnd(edit.end, duration));
  const FRAME = 1000 / 23.976;
  /** Layout B looks at one end at a time. */
  let which = $state<0 | 1>(0);
  const ends = $derived([
    { i: 0 as const, name: 'Skip starts', at: edit.start },
    { i: 1 as const, name: 'Story goes on', at: edit.end },
  ]);
  const editing = $derived(!!edit.skip || edit.adding);
  $effect(() => {
    void [edit.start, edit.end];
    const wait = setTimeout(() => edit.follow(), 300);
    return () => clearTimeout(wait);
  });
  const sheets = (i: 0 | 1) => (edit.edges ? [edit.edges.near[i], edit.edges.far[i]] : []);
</script>

{#snippet film(i: 0 | 1)}
  {#if i === 0}
    <Film bind:at={edit.start} min={0} max={edit.end - 1000} sheets={sheets(0)} cuts={edit.edges?.cuts[0] ?? []} name="Skip starts" side="start" />
  {:else}
    <Film bind:at={edit.end} min={edit.start + 1000} max={duration} sheets={sheets(1)} cuts={edit.edges?.cuts[1] ?? []} name="Story goes on" side="end" />
  {/if}
{/snippet}

<div class="editor l-{layout}">
  <header class="top">
    <button class="icon" type="button" aria-label="Back" onclick={() => back('/')}><Icon name="chevron-left" /></button>
    <div class="t">
      <h1>{edit.view?.episode.show ?? ''}</h1>
      <small>{edit.view ? place(edit.view.episode) : ''}{#if edit.view?.episode.title}<span class="wide">, {edit.view.episode.title}</span>{/if}</small>
    </div>
    <div class="tray" role="radiogroup" aria-label="Which skip">
      {#each KINDS as k (k)}<button type="button" role="radio" aria-checked={edit.kind === k} onclick={() => edit.show(k)}>{KIND[k]}</button>{/each}
    </div>
  </header>

  {#if edit.view && !editing}
    <section class="none"><Icon name="circle-dashed" /><h2>No {word} skip here</h2>{#if !edit.done}<button class="btn" type="button" onclick={edit.add}><Icon name="plus" />Add one</button>{/if}</section>
  {:else if edit.view && editing}
    {#if layout === 'a'}
      <div class="ends">
        {#each ends as { i, name, at } (i)}
          {const seen = $derived(litFrom(sheets(i), i ? at : at - FRAME, i ? 1 : -1))}
          <section class="end">
            <h2>{name}</h2>
            {#if i === 1 && closing}
              <div class="close"><b>Skips to the end</b><button class="btn" type="button" onclick={() => (edit.end = duration - 30000)}>A scene follows</button></div>
            {:else}
              <div class="pair">
                {#if i}<Shot {id} at={at - FRAME} sheets={sheets(i)} label="Skipped" dim />{/if}
                <Shot {id} at={seen.at} sheets={sheets(i)} label={seen.black ? (i ? 'Black, then you see' : 'You see, then black') : 'You see'} />
                {#if !i}<Shot {id} {at} sheets={sheets(i)} label="Skipped" dim />{/if}
              </div>
              {@render film(i)}
            {/if}
          </section>
        {/each}
      </div>
      <Whole bind:start={edit.start} bind:end={edit.end} {duration} kind={edit.kind} />
    {:else}
      {const e = $derived(ends[which]!)}
      <section class="one">
        <Shot {id} at={litFrom(sheets(which), which ? e.at : e.at - FRAME, which ? 1 : -1).at} sheets={sheets(which)} label={which ? 'The first picture after the skip' : 'The last picture before the skip'} />
        <div class="two" role="radiogroup" aria-label="Which end">
          {#each ends as { i, name, at } (i)}
            <button type="button" role="radio" aria-checked={which === i} onclick={() => (which = i)}><small>{name}</small><b>{clock(at, true)}</b></button>
          {/each}
        </div>
        {@render film(which)}
      </section>
    {/if}
  {/if}

  <footer class="do" aria-live="polite">
    {#if edit.failed}<p class="bad"><Icon name="triangle-alert" />{edit.failed}</p>
    {:else if edit.done && !edit.moved}<p class="ok"><Icon name={edit.done.state === 'in_plex' ? 'circle-check' : 'clock'} />{edit.done.message}</p>
    {:else}<p class="len">{editing ? `Skips ${long(edit.end - edit.start)}` : ''}</p>{/if}
    {#if edit.done && !(editing && edit.moved)}
      <button class="btn" type="button" disabled={edit.busy} onclick={edit.undo}><Icon name="undo-2" />Undo</button>
      <button class="btn primary" type="button" onclick={() => back('/')}>Done</button>
    {:else}
      {#if edit.skip}<button class="btn" type="button" disabled={edit.busy} onclick={edit.none}>No {word}</button>{/if}
      <button class="btn primary" type="button" disabled={edit.busy || !editing || (!edit.moved && !edit.asked)} aria-busy={edit.busy} onclick={edit.save}>{edit.busy ? 'Saving' : edit.asked && !edit.moved ? "Yes, that's right" : 'Save'}</button>
    {/if}
  </footer>
</div>
