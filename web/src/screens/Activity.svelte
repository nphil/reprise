<script lang="ts">
  import { post } from '../lib/api';
  import { plural } from '../lib/format';
  import { remote } from '../lib/use.svelte';
  import type { Activity, Done } from '../lib/types';
  import Icon from '../ui/Icon.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  let again = $state(0);
  let busy = $state('');
  const page = remote<Activity>(() => '/api/app/activity', () => again);
  async function undo(key: string, items: Done[]) {
    busy = key;
    await post('/api/app/undo', { ids: items.map((i) => i.id) }).catch(() => undefined);
    busy = '';
    again++;
  }
</script>

<h1 class="big">Activity</h1>
{#if page.error && !page.data}<TroubleBox trouble={page.error} retry={() => again++} />
{:else if page.data}
  {const a = $derived(page.data)}
  {#if a.now}<section class="nowb" role="status"><b>{a.now.text}</b><small>{a.now.waiting ? `${plural(a.now.waiting, 'episode')} after this` : ''}</small><span class="bar"><i style:transform="scaleX({a.now.share})"></i></span></section>{/if}
  {#each a.days as d (d.day)}
    {const open = $derived(d.items.filter((i) => !i.undone))}
    <section class="day">
      <header><h2>{d.day}</h2><button class="btn" type="button" disabled={!open.length || !!busy} onclick={() => undo(d.day, open)}>Undo all</button></header>
      <ul>{#each d.items as i (i.id)}
        <li class={{ undone: i.undone }}><a href="/skip/{i.episode.id}"><img src={i.episode.poster} alt="" loading="lazy" /><span class="t"><b>{i.episode.show}</b><small>S{i.episode.season} E{i.episode.episode}, {i.what}</small></span></a>
          <button class="btn" type="button" disabled={i.undone || !!busy} onclick={() => undo(i.id, [i])}>{i.undone ? 'Undone' : 'Undo'}</button></li>
      {/each}</ul>
    </section>
  {:else}<p class="empty">Nothing yet.</p>{/each}
{/if}
