<script lang="ts">
  import { go, route } from '../lib/router.svelte';

  /** The parts of one group, side by side, so none is a long page. */
  let { parts, open }: { parts: [string, string][]; open: string } = $props();
</script>

<div class="tray" role="radiogroup" aria-label="Part">
  {#each parts as [id, name] (id)}<button type="button" role="radio" aria-checked={open === id} onclick={() => go(`${route.path}?part=${id}`, true)}>{name}</button>{/each}
</div>
