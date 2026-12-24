<script lang="ts">
  import { get, on401, troubleOf } from './lib/api';
  import { route } from './lib/router.svelte';
  import './lib/theme.svelte';
  import type { Kind, Me, Trouble } from './lib/types';
  import Activity from './screens/Activity.svelte';
  import Door from './screens/Door.svelte';
  import Editor from './screens/Editor.svelte';
  import First from './screens/First.svelte';
  import Home from './screens/Home.svelte';
  import Library from './screens/Library.svelte';
  import Settings from './screens/Settings.svelte';
  import Show from './screens/Show.svelte';
  import Rail from './ui/Rail.svelte';
  import TroubleBox from './ui/Trouble.svelte';

  const part = $derived(route.path.split('/').slice(1).map(decodeURIComponent));
  const query = $derived(new URLSearchParams(route.search));
  let me = $state<Me | null>(null);
  let trouble = $state<Trouble | null>(null);
  async function start() {
    trouble = null;
    try {
      me = await get<Me>('/api/app/me');
    } catch (error) {
      trouble = troubleOf(error);
    }
  }
  on401.run = () => me && (me.signed_in = false);
  void start();
</script>

{#if !me}
  <main id="page" class="full" tabindex="-1">{#if trouble}<div class="door"><TroubleBox {trouble} retry={start} /></div>{/if}</main>
{:else if !me.signed_in}
  <main id="page" class="full" tabindex="-1"><Door {me} /></main>
{:else if !me.ready}
  <main id="page" class="full" tabindex="-1"><First /></main>
{:else if part[0] === 'skip' && part[1]}
  <main id="page" class="full" tabindex="-1">{#key route.path}<Editor id={part[1]} kind={query.get('kind') as Kind | null} change={query.get('done')} />{/key}</main>
{:else}
  <Rail />
  <main id="page" class="page" tabindex="-1">
    {#if part[0] === 'library' && part[1]}{#key part[1]}<Show id={part[1]} />{/key}
    {:else if part[0] === 'library'}<Library />
    {:else if part[0] === 'activity'}<Activity />
    {:else if part[0] === 'settings'}<Settings group={part[1] ?? ''} {me} />
    {:else}<Home />{/if}
  </main>
{/if}
