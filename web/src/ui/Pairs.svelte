<script lang="ts">
  import { task } from '../lib/use.svelte';
  import type { Pair } from '../lib/types';
  import Field from './Field.svelte';
  import Icon from './Icon.svelte';

  /** The same folder under two names, one row each. A row he is still typing is kept here until both are filled in. */
  let { list, there, hints, none, save }: { list: Pair[]; there: string; hints: [string, string]; none: string; save: (list: Pair[]) => Promise<void> } = $props();
  const work = task();
  let extra = $state<Pair | null>(null);
  const pairs = $derived([...list, ...(extra ? [extra] : [])]);
  async function change(i: number, to: Partial<Pair>) {
    const next = pairs.map((p, j) => (j === i ? { ...p, ...to } : { ...p }));
    if (!next[i]!.plex || !next[i]!.here) return void (extra = next[i]!);
    await save(next);
    if (i >= list.length - 1) extra = null;
  }
  const drop = (i: number) => (i >= list.length ? void (extra = null) : void work.run(`drop${i}`, () => save(list.filter((_, j) => j !== i))));
</script>

{#each pairs as p, i (i)}
  <div class="pairs"><Field label={there} value={p.plex} placeholder={hints[0]} set={(plex) => change(i, { plex })} /><Field label="Here" value={p.here} placeholder={hints[1]} set={(here) => change(i, { here })} />
    <button class="icon" type="button" aria-label="Remove {p.plex || 'this folder'}" disabled={!!work.busy} onclick={() => drop(i)}><Icon name="trash-2" /></button></div>
{:else}<p class="empty">{none}</p>{/each}
{#if !extra}<button class="btn" type="button" onclick={() => (extra = { plex: '', here: '' })}><Icon name="plus" />Add a folder</button>{/if}
{#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
