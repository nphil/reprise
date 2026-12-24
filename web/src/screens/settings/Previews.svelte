<script lang="ts">
  import type { Extras, Tell } from '../../lib/types';
  import Choice from '../../ui/Choice.svelte';
  import Make from '../../ui/Make.svelte';
  import More from '../../ui/More.svelte';
  import Stepper from '../../ui/Stepper.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { x, tell }: { x: Extras; tell: Tell } = $props();
  const p = $derived(x.previews);
  const set = (previews: Record<string, unknown>) => tell('PATCH', '', { previews });
  /** What a script or an earlier version set stays on the list for as long as it is what he has. */
  const withOwn = <T,>(list: [T, string][], now: T): [T, string][] => (list.some(([v]) => v === now) ? list : [...list, [now, 'As it was set before']]);
</script>

{#each p.servers as s (s.id)}<Switch label={p.servers.length > 1 ? s.name : `Make them for ${s.name}`} on={s.on} set={(on) => set({ servers: { [s.id]: on } })} />
{:else}<p class="empty">Connect Plex first.</p>{/each}
{#if p.servers.some((s) => s.on)}
  <Make label="Make them now" start={() => tell('POST', '/make', { what: 'previews' })} />
  <More>
    <Stepper label="Seconds between pictures" value={p.every} min={1} max={60} set={(every) => set({ every })} />
    {#if p.chapters !== null}<Switch label="Chapter pictures in Plex too" on={p.chapters} set={(chapters) => set({ chapters })} />{/if}
    <Choice label="Picture quality" value={p.quality} options={withOwn([[2, 'Best, larger files'], [4, 'Good'], [7, 'Small files']], p.quality)} set={(quality) => set({ quality })} />
    <Choice label="HDR video" value={p.hdr} options={withOwn([['hable', 'Natural'], ['mobius', 'Brighter'], ['reinhard', 'Softer']], p.hdr)} set={(hdr) => set({ hdr })} />
  </More>
{/if}
