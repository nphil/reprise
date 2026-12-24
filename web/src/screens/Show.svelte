<script lang="ts">
  import { post } from '../lib/api';
  import { clock, KIND, toEnd } from '../lib/format';
  import { back, go, route } from '../lib/router.svelte';
  import { remote } from '../lib/use.svelte';
  import type { ShowPage } from '../lib/types';
  import Bar from '../ui/Bar.svelte';
  import Icon from '../ui/Icon.svelte';
  import Pic from '../ui/Pic.svelte';
  import Switch from '../ui/Switch.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  let { id }: { id: string } = $props();
  const season = $derived(new URLSearchParams(route.search).get('season'));
  const page = remote<ShowPage>(() => `/api/app/show?id=${encodeURIComponent(id)}${season === null ? '' : `&season=${season}`}`);
  /** The show stays while another season is fetched; its rows are the old season's, so they can't be opened. */
  let kept: ShowPage | null = null;
  const show = $derived.by(() => (kept = page.data ?? kept));
  const open = $derived(season === null ? show?.season : Number(season));
</script>

<button class="crumb" type="button" onclick={() => back('/library')}><Icon name="chevron-left" />Library</button>
{#if page.error && !page.data}<TroubleBox trouble={page.error} retry={page.again} />
{:else if show}
  <div class="show">
    <header>
      <Pic src={show.poster} name={show.name} />
      <div><h1>{show.name}</h1>
        <Switch label="Do this show first" on={show.first} set={async (on) => { await post('/api/app/first', { id, on }); await page.again(); }} />
      </div>
    </header>
    <div>
      {#if show.seasons.length > 1}
        <div class="tray" role="radiogroup" aria-label="Season">
          {#each show.seasons as s (s.number)}<button type="button" role="radio" aria-checked={s.number === open} onclick={() => go(`?season=${s.number}`, true)}>{s.number ? `Season ${s.number}` : 'Specials'}{#if s.questions}<span class="count">{s.questions}</span>{/if}</button>{/each}
        </div>
      {/if}
      <ul class="eps" aria-busy={!page.data} inert={!page.data}>
        {#each show.episodes as e (e.id)}
          <li><a href="/skip/{e.id}">
            <span class="n">{e.episode}</span>
            <span class="t"><b>{e.title || `Episode ${e.episode}`}</b><Bar skips={e.skips} duration={e.duration_ms} /></span>
            <span class="sum">{#each e.skips as s (s.kind)}<small><span class="key {s.kind}"></span>{KIND[s.kind]} {clock(s.start_ms)} to {toEnd(s.end_ms, e.duration_ms) ? 'end' : clock(s.end_ms)}</small>{:else}<small>{e.checked ? 'No skips' : 'Not looked at yet'}</small>{/each}</span>
            {#if e.questions}<span class="count">?</span>{:else}<Icon name="chevron-right" />{/if}
          </a></li>
        {/each}
      </ul>
    </div>
  </div>
{:else}<div class="skeleton" aria-busy="true" aria-label="Loading"><div class="shape head"></div><div class="shape tall"></div></div>{/if}
