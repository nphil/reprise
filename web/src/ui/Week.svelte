<script lang="ts">
  import { DAYS } from '../lib/format';

  /** Which days of the week. The last one can't be taken away. */
  let { days, set }: { days: string[]; set: (days: string[]) => void } = $props();
  const toggle = (day: string) => {
    const next = DAYS.map(([id]) => id as string).filter((d) => (d === day) !== days.includes(d));
    if (next.length) set(next);
  };
</script>

<div class="week" role="group" aria-label="Days">{#each DAYS as [id, name] (id)}<button type="button" aria-pressed={days.includes(id)} aria-label={name} onclick={() => toggle(id)}>{name.slice(0, 2)}</button>{/each}</div>
