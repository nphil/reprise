<script lang="ts">
  import { plural } from '../lib/format';
  import { remote } from '../lib/use.svelte';
  import type { Show } from '../lib/types';
  import Icon from '../ui/Icon.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  let again = $state(0);
  let find = $state('');
  const shows = remote<Show[]>(() => '/api/app/library', () => again);
  const plain = (s: string) => s.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
  const found = $derived((shows.data ?? []).filter((s) => plain(s.name).includes(plain(find.trim()))));
</script>

<header class="head"><h1>Library</h1>
  <label class="search"><Icon name="search" /><input type="search" placeholder="Find a show" bind:value={find} aria-label="Find a show" /></label>
</header>
{#if shows.error && !shows.data}<TroubleBox trouble={shows.error} retry={() => again++} />
{:else if !shows.data}<div class="wall" aria-busy="true" aria-label="Loading">{#each { length: 12 } as _, i (i)}<div class="shape poster"></div>{/each}</div>
{:else if !found.length}<p class="empty">{find ? 'Nothing by that name.' : 'No shows yet.'}</p>
{:else}
  <ul class="wall">
    {#each found as s (s.name)}
      <li><a href="/library/{encodeURIComponent(s.name)}">
        <span class="poster"><img src={s.poster} alt="" loading="lazy" />{#if s.questions}<span class="count">{s.questions}</span>{/if}</span>
        <b>{s.name}</b><small>{s.skips === s.episodes ? plural(s.episodes, 'episode') : `${s.skips} of ${plural(s.episodes, 'episode')}`}</small>
      </a></li>
    {/each}
  </ul>
{/if}
