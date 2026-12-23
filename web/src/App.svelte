<script lang="ts">
  import { route } from './lib/router.svelte';
  import './lib/theme.svelte';
  import type { Kind } from './lib/types';
  import Activity from './screens/Activity.svelte';
  import Editor from './screens/Editor.svelte';
  import Home from './screens/Home.svelte';
  import Library from './screens/Library.svelte';
  import Settings from './screens/Settings.svelte';
  import Show from './screens/Show.svelte';
  import Rail from './ui/Rail.svelte';

  const part = $derived(route.path.split('/').slice(1).map(decodeURIComponent));
  const query = $derived(new URLSearchParams(route.search));
  // SAMPLE ONLY: the second layouts. Goes away once one is chosen.
  const asked = new URLSearchParams(location.search).get('layout');
  if (asked) sessionStorage.setItem('layout', asked);
  const layout = sessionStorage.getItem('layout') ?? 'a';
  const editing = $derived(part[0] === 'skip' && !!part[1]);
</script>

{#if editing}
  <main id="page" class="full" tabindex="-1">{#key route.path}<Editor id={part[1]!} kind={query.get('kind') as Kind | null} {layout} />{/key}</main>
{:else}
  <Rail />
  <main id="page" class="page" tabindex="-1">
    {#if part[0] === 'library' && part[1]}{#key part[1]}<Show name={part[1]} />{/key}
    {:else if part[0] === 'library'}<Library />
    {:else if part[0] === 'activity'}<Activity />
    {:else if part[0] === 'settings'}<Settings group={part[1] ?? ''} />
    {:else}<Home {layout} />{/if}
  </main>
{/if}
