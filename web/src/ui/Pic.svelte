<script lang="ts">
  /** A picture from Plex. Where Plex has none, the name stands in its place. */
  let { src, name, lazy = false }: { src: string; name: string; lazy?: boolean } = $props();
  let missing = $state('');
</script>

{#if !src || missing === src}<span class="pic" aria-hidden="true"><span>{name}</span></span>
{:else}<img class="pic" {src} alt="" loading={lazy ? 'lazy' : 'eager'} onerror={() => (missing = src)} />{/if}
