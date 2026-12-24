<script lang="ts">
  import type { Extras, Tell } from '../../lib/types';
  import Make from '../../ui/Make.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { x, tell }: { x: Extras; tell: Tell } = $props();
  const l = $derived(x.loudness);
  const set = (loudness: Record<string, unknown>) => tell('PATCH', '', { loudness });
</script>

{#if !l}<p class="empty">Connect Plex first.</p>
{:else}
  <Switch label="Measure loudness for Plex" on={l.on} set={(on) => set({ on })} />
  {#if l.on}
    <Make label="Measure now" start={() => tell('POST', '/make', { what: 'loudness' })} />
    <h3>Libraries</h3>
    {#each l.libraries as r (r.id)}<Switch label={r.name} on={r.on} set={(on) => set({ libraries: { [r.id]: on } })} />{/each}
  {/if}
{/if}
