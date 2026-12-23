<script lang="ts">
  import { post } from '../lib/api';
  import { clock, KIND, toEnd } from '../lib/format';
  import { back, go, route } from '../lib/router.svelte';
  import { remote } from '../lib/use.svelte';
  import type { ShowPage } from '../lib/types';
  import Bar from '../ui/Bar.svelte';
  import Icon from '../ui/Icon.svelte';
  import Switch from '../ui/Switch.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  let { name }: { name: string } = $props();
  let again = $state(0);
  const page = remote<ShowPage>(() => `/api/app/show?name=${encodeURIComponent(name)}`, () => again);
  const wanted = $derived(Number(new URLSearchParams(route.search).get('season') ?? NaN));
  const season = $derived(page.data?.seasons.find((s) => s.number === wanted) ?? page.data?.seasons[0]);
</script>

<button class="crumb" type="button" onclick={() => back('/library')}><Icon name="chevron-left" />Library</button>
{#if page.error && !page.data}<TroubleBox trouble={page.error} retry={() => again++} />
{:else if page.data && season}
  <div class="show">
    <header>
      <img src={page.data.poster} alt="" />
      <div><h1>{page.data.name}</h1>
        <Switch label="Do this show first" on={page.data.first} set={async (on) => { await post('/api/app/first', { name, on }); page.data!.first = on; }} />
      </div>
    </header>
    <div>
      {#if page.data.seasons.length > 1}
        <div class="tray" role="radiogroup" aria-label="Season">
          {#each page.data.seasons as s (s.number)}<button type="button" role="radio" aria-checked={s === season} onclick={() => go(`?season=${s.number}`, true)}>{s.number ? `Season ${s.number}` : 'Specials'}</button>{/each}
        </div>
      {/if}
      <ul class="eps">
        {#each season.episodes as e (e.id)}
          <li><a href="/skip/{e.id}">
            <span class="n">{e.episode}</span>
            <span class="t"><b>{e.title || `Episode ${e.episode}`}</b><Bar skips={e.skips} duration={e.duration_ms} /></span>
            <span class="sum">{#each e.skips as s (s.kind)}<small><span class="key {s.kind}"></span>{KIND[s.kind]} {clock(s.start_ms)} to {toEnd(s.end_ms, e.duration_ms) ? 'end' : clock(s.end_ms)}</small>{:else}<small>No skips</small>{/each}</span>
            <Icon name="chevron-right" />
          </a></li>
        {/each}
      </ul>
    </div>
  </div>
{/if}
