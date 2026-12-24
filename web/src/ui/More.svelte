<script lang="ts">
  import type { Snippet } from 'svelte';
  import Icon from './Icon.svelte';

  /** What hardly anybody changes, out of the way until it is asked for. */
  let { children }: { children: Snippet } = $props();
  let open = $state(false);
</script>

<button class="btn quiet more" type="button" aria-expanded={open} onclick={() => (open = !open)}><Icon name={open ? 'minus' : 'plus'} />{open ? 'Less' : 'More'}</button>
{#if open}<div class="stack">{@render children()}</div>{/if}
