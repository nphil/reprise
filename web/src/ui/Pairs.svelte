<script lang="ts">
  import { troubleOf } from '../lib/api';
  import type { Pair } from '../lib/types';
  import Field from './Field.svelte';
  import Icon from './Icon.svelte';

  type Edit = (list: Pair[]) => Pair[];
  /** The same folder under two names, one row each. A row he is still typing is kept here until both are filled in.
   * `save` makes its change to the list the server holds when it is its turn, so the server's own `was` goes along. */
  let { list, there, hints, none, save }: { list: Pair[]; there: string; hints: [string, string]; none: string; save: (edit: Edit) => Promise<unknown> } = $props();
  let failed = $state('');
  let extra = $state<Pair | null>(null);
  /** Changes on their way: what he sees is what the server holds with these made. */
  let sent = $state.raw<Edit[]>([]);
  const saved = $derived(sent.reduce((all, edit) => edit(all), list));
  const pairs = $derived([...saved, ...(extra ? [extra] : [])]);
  const like = (a: Pair) => (b: Pair) => a.plex === b.plex && a.here === b.here;

  async function send(edit: Edit) {
    failed = '';
    sent = [...sent, edit];
    try {
      await save(edit);
    } finally {
      sent = sent.filter((e) => e !== edit);
    }
  }
  async function change(i: number, to: Partial<Pair>) {
    const row = pairs[i]!;
    const next = { ...row, ...to };
    if (!next.plex || !next.here) return void (extra = next);
    if (i < saved.length) return send((all) => all.map((p) => (like(row)(p) ? { ...p, ...to } : p)));
    extra = null;
    try {
      await send((all) => (all.some(like(next)) ? all : [...all, next]));
    } catch (error) {
      extra ??= next; // refused: he has it to put right
      throw error;
    }
  }
  function drop(i: number) {
    if (i >= saved.length) return void (extra = null);
    const row = saved[i]!;
    send((all) => {
      const at = all.findIndex(like(row));
      return all.filter((_, j) => j !== at);
    }).catch((error: unknown) => (failed = troubleOf(error).text));
  }
</script>

{#each pairs as p, i (i)}
  <div class="pairs"><Field label={there} value={p.plex} placeholder={hints[0]} set={(plex) => change(i, { plex })} /><Field label="Here" value={p.here} placeholder={hints[1]} set={(here) => change(i, { here })} />
    <button class="icon" type="button" aria-label="Remove {p.plex || 'this folder'}" onclick={() => drop(i)}><Icon name="trash-2" /></button></div>
{:else}<p class="empty">{none}</p>{/each}
{#if !extra}<button class="btn" type="button" onclick={() => (extra = { plex: '', here: '' })}><Icon name="plus" />Add a folder</button>{/if}
{#if failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{failed}</p>{/if}
