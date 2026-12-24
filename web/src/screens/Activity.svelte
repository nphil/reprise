<script lang="ts">
  import { post } from '../lib/api';
  import { day, place, plural, short } from '../lib/format';
  import { remote, task } from '../lib/use.svelte';
  import type { Activity, Done } from '../lib/types';
  import Icon from '../ui/Icon.svelte';
  import Pic from '../ui/Pic.svelte';
  import Problems from '../ui/Problems.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  const page = remote<Activity>(() => '/api/app/activity', () => 15);
  const a = $derived(page.data);
  const now = $derived(a?.now);
  const hold = task();
  let shown = $state(3);
  /** Undone just now, before the list says so. */
  let gone = $state<Record<string, true>>({});
  const days = $derived.by(() => {
    const by = new Map<string, Done[]>();
    for (const d of a?.done ?? []) if (!gone[d.id]) by.set(day(d.at), [...(by.get(day(d.at)) ?? []), d]);
    return [...by];
  });
  const did = (d: Done) => (d.kinds.length > 1 ? 'intro and credits' : d.kinds[0]);
  const doing = $derived(
    !now ? '' : now.held === 'you' ? 'Paused' : now.held === 'quiet' ? `Resting${now.until ? ` until ${now.until}` : ''}` : now.held === 'watching' ? 'Waiting, somebody is watching' : now.episode ? now.episode.show : now.waiting ? 'About to begin' : 'Nothing to do',
  );

  let undoing = $state({ day: '', left: 0 });
  let failed = $state({ day: '', text: '' });
  async function undoAll(name: string, items: Done[]) {
    undoing = { day: name, left: items.length };
    failed = { day: '', text: '' };
    let not = 0;
    for (const item of items) {
      try {
        await post('/api/app/take-back', { id: item.id });
        gone[item.id] = true;
      } catch {
        not++;
      }
      undoing.left--;
    }
    undoing.day = '';
    if (not) failed = { day: name, text: `${plural(not, 'episode')} could not be undone. Plex did not take it.` };
    page.again();
  }
</script>

<h1 class="big">Activity</h1>
{#if page.error && !a}<TroubleBox trouble={page.error} retry={page.again} />
{:else if !a || !now}<div class="skeleton" aria-busy="true" aria-label="Loading"><div class="shape"></div><div class="shape tall"></div></div>
{:else}
  <section class="nowb">
    <span class="t" role="status"><b>{doing}</b><small>{!now.held && now.episode ? `${place(now.episode)}${now.waiting ? `, ${now.waiting.toLocaleString('en')} waiting` : ''}` : now.waiting ? `${plural(now.waiting, 'episode')} to look at` : ''}</small></span>
    {#if now.held === 'you' || !now.held}
      <button class="btn" type="button" disabled={!!hold.busy} onclick={() => hold.run('hold', () => post(`/api/processing/${now.held ? 'resume' : 'pause'}`)).then(page.again)}><Icon name={now.held ? 'play' : 'pause'} />{now.held ? 'Carry on' : 'Pause'}</button>
    {/if}
    {#if !now.held && now.share !== null}<span class="bar"><i style:transform="scaleX({now.share})"></i></span>{/if}
  </section>
  {#each now.besides as b (b.id)}
    <section class="nowb"><span class="t"><b>{b.name}</b><small>{b.state === 'paused' ? 'Paused' : now.held || b.state === 'waiting' ? 'Waits its turn' : b.about && b.about !== b.name ? b.about : 'Working'}</small></span>
      <span class="keys"><button class="btn" type="button" disabled={!!hold.busy} onclick={() => hold.run(b.id, () => post(`/api/jobs/${b.id}/${b.state === 'paused' ? 'resume' : 'pause'}`)).then(page.again)}><Icon name={b.state === 'paused' ? 'play' : 'pause'} />{b.state === 'paused' ? 'Carry on' : 'Pause'}</button>
        <button class="btn" type="button" disabled={!!hold.busy} onclick={() => hold.run(b.id, () => post(`/api/jobs/${b.id}/cancel`)).then(page.again)}><Icon name="x" />Stop</button></span>
      {#if b.share !== null}<span class="bar"><i style:transform="scaleX({b.share})"></i></span>{/if}</section>
  {/each}
  {#if hold.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{hold.failed}</p>{/if}
  <div class="problems"><Problems list={a.problems} again={page.again} /></div>
  {#each days.slice(0, shown) as [name, items] (name)}
    <section class="days">
      <header><h2>{name}</h2><small>{plural(items.length, 'episode')}</small>
        <button class="btn" type="button" disabled={!!undoing.day} onclick={() => undoAll(name, items)}><Icon name="undo-2" />{undoing.day === name ? `Undoing, ${undoing.left} to go` : 'Undo all'}</button></header>
      {#if failed.day === name}<p class="bad" role="alert"><Icon name="triangle-alert" />{failed.text}</p>{/if}
      <ul>{#each items as d (d.id)}
        <li><a href="/skip/{d.episode.id}?kind={d.kinds[0]}&done={encodeURIComponent(d.id)}"><Pic src={d.episode.poster} name={d.episode.show} lazy /><span class="t"><b>{d.episode.show}</b><small>{short(d.episode)}, {did(d)}</small></span><Icon name="chevron-right" /></a></li>
      {/each}</ul>
    </section>
  {:else}<p class="empty">Nothing done by itself yet.</p>{/each}
  {#if days.length > shown}<button class="btn" type="button" onclick={() => (shown += 7)}>Earlier</button>{/if}
{/if}
