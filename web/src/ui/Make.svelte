<script lang="ts">
  import { task } from '../lib/use.svelte';
  import Icon from './Icon.svelte';

  /** Starts a piece of work and says where to watch it. */
  let { label, start }: { label: string; start: () => Promise<void> } = $props();
  const work = task();
  let begun = $state(false);
</script>

<div class="line">
  {#if begun}<span class="ok" role="status"><Icon name="check" />Started</span><a class="btn" href="/activity">Watch it</a>
  {:else}<button class="btn" type="button" disabled={!!work.busy} aria-busy={!!work.busy} onclick={async () => void (begun = await work.run('make', start))}><Icon name="play" />{label}</button>{/if}
</div>
{#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
