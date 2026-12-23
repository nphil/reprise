<script lang="ts">
  import { clock, KIND } from '../lib/format';
  import type { Skip } from '../lib/types';

  /** A whole episode as one line, with the parts that are skipped. */
  let { skips, duration }: { skips: Skip[]; duration: number } = $props();
  const text = $derived(skips.map((s) => `${KIND[s.kind]} ${clock(s.start_ms)} to ${clock(s.end_ms)}`).join(', ') || 'No skips');
</script>

<span class="tl" role="img" aria-label={text}>
  {#each skips as s (s.kind)}<i class="{s.kind} {s.state}" style="left:{(s.start_ms / duration) * 100}%;width:{Math.max(0.8, ((s.end_ms - s.start_ms) / duration) * 100)}%"></i>{/each}
</span>
