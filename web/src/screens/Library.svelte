<script lang="ts">
  import { plural } from '../lib/format';
  import { go, route } from '../lib/router.svelte';
  import { remote } from '../lib/use.svelte';
  import type { Library } from '../lib/types';
  import Icon from '../ui/Icon.svelte';
  import Pic from '../ui/Pic.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  const page = remote<Library>(() => '/api/app/library');
  const l = $derived(page.data);
  const query = $derived(new URLSearchParams(route.search));
  const films = $derived(query.has('films') || (!!l && !l.shows.length && !!l.films.length));
  let find = $state(new URLSearchParams(location.search).get('find') ?? '');
  const address = (movies: boolean) => {
    const to = new URLSearchParams([...(movies ? [['films', '1']] : []), ...(find.trim() ? [['find', find.trim()]] : [])] as string[][]);
    return `/library${to.size ? `?${to}` : ''}`;
  };
  const plain = (s: string) => s.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
  const wanted = $derived(plain(find.trim()));
  const tiles = $derived(
    (films
      ? (l?.films ?? []).map((f) => ({ ...f, href: `/skip/${f.id}`, note: '' }))
      : (l?.shows ?? []).map((s) => ({ ...s, href: `/library/${encodeURIComponent(s.id)}`, note: plural(s.episodes, 'episode') }))
    ).filter((x) => plain(x.name).includes(wanted)),
  );
</script>

<header class="head"><h1>Library</h1>
  {#if l?.shows.length && l.films.length}
    <div class="tray" role="radiogroup" aria-label="What to show">
      <button type="button" role="radio" aria-checked={!films} onclick={() => go(address(false), true)}>Shows</button>
      <button type="button" role="radio" aria-checked={films} onclick={() => go(address(true), true)}>Films</button>
    </div>
  {/if}
  <label class="search"><Icon name="search" /><input type="search" placeholder={films ? 'Find a film' : 'Find a show'} bind:value={find} oninput={() => go(address(films), true)} aria-label={films ? 'Find a film' : 'Find a show'} /></label>
</header>
{#if page.error && !l}<TroubleBox trouble={page.error} retry={page.again} />
{:else if !l}<div class="wall" aria-busy="true" aria-label="Loading">{#each { length: 12 } as _, i (i)}<div class="shape poster"></div>{/each}</div>
{:else if !tiles.length}<p class="empty">{find ? 'Nothing by that name.' : 'Nothing here yet.'}</p>
{:else}
  <ul class="wall">
    {#each tiles as x (x.id)}
      <li><a href={x.href}>
        <span class="poster"><Pic src={x.poster} name={x.name} lazy />{#if x.questions}<span class="count" aria-label={plural(x.questions, 'question')}>{x.questions}</span>{/if}</span>
        <b>{x.name}</b>{#if x.note}<small>{x.note}</small>{/if}
      </a></li>
    {/each}
  </ul>
{/if}
