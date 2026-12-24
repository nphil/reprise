<script lang="ts">
  import { DAYS } from '../lib/format';
  import { wished } from '../lib/use.svelte';
  import Icon from './Icon.svelte';

  /** Which days of the week, each tap taken at once. The last one can't be taken away. */
  let { days, set }: { days: string[]; set: (days: string[]) => Promise<unknown> } = $props();
  const now = wished(() => days, (to: string[]) => set(to));
  const toggle = (day: string) => {
    const next = DAYS.map(([id]) => id as string).filter((d) => (d === day) !== now.value.includes(d));
    if (next.length) void now.set(next);
  };
</script>

<div class="week" role="group" aria-label="Days" aria-busy={now.busy}>{#each DAYS as [id, name] (id)}<button type="button" aria-pressed={now.value.includes(id)} aria-label={name} onclick={() => toggle(id)}>{name.slice(0, 2)}</button>{/each}</div>
{#if now.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{now.failed}</p>{/if}
