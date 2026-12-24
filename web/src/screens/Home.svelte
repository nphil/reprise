<script lang="ts">
  import { post } from '../lib/api';
  import { ago, asking, clock, KIND, KINDS, place, plural, short, toEnd } from '../lib/format';
  import { ahead } from '../lib/pictures';
  import { asked, keep } from '../lib/questions.svelte';
  import { remote, task } from '../lib/use.svelte';
  import type { Episode, Extras, Home, Kind } from '../lib/types';
  import Bar from '../ui/Bar.svelte';
  import Icon from '../ui/Icon.svelte';
  import Pic from '../ui/Pic.svelte';
  import Problems from '../ui/Problems.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  let sends = $state(0);
  const home = remote<Home>(() => '/api/app/home', () => (sends ? 4 : 30));
  const h = $derived(home.data);
  // Without Plex, Emby or Jellyfin may still be connected: they get the preview pictures.
  const extras = remote<Extras>(() => (h && !h.connected ? '/api/app/extras' : null));
  const others = $derived(extras.data?.others.map((o) => o.name) ?? []);
  const work = task();
  const last = $derived(h?.watched[0]);
  const before = $derived(h?.watched.slice(1) ?? []);
  const q = $derived(asked.list[0]);
  const to = (e: Episode, kind: Kind) => `/skip/${e.id}?kind=${kind}`;
  const span = (e: Episode, kind: Kind) => {
    const s = e.skips.find((x) => x.kind === kind);
    if (!s) return e.checked ? 'None' : 'Not looked at yet';
    return `${clock(s.start_ms)} to ${toEnd(s.end_ms, e.duration_ms) ? 'the end' : clock(s.end_ms)}${s.state === 'waiting' ? ', not in Plex yet' : ''}`;
  };
  const run = (path: string) => work.run(path, () => post(path)).then(home.again);

  $effect(() => {
    if (!h) return;
    keep(h.questions);
    sends = h.sends_left;
  });
  // What he most likely taps next is ready before he does.
  let ready = '';
  $effect(() => {
    if (!last || ready === last.id) return;
    ready = last.id;
    const first = q;
    const wait = setTimeout(async () => {
      if (first) await ahead(first.episode.id, [first]);
      await ahead(last.id, last.skips);
    }, 400);
    return () => clearTimeout(wait);
  });
</script>

{#if home.error && !h}<TroubleBox trouble={home.error} retry={home.again} />
{:else if !h || (!h.connected && !extras.data && !extras.error)}<div class="skeleton" aria-busy="true" aria-label="Loading"><div class="shape head"></div><div class="shape tall"></div><div class="shape"></div></div>
{:else if !h.connected && others.length}
  <section class="start"><Icon name="tv" /><h1>{others.join(' and ')} {others.length > 1 ? 'are' : 'is'} connected</h1><p>Skips need Plex.</p><a class="btn primary" href="/settings/plex">Connect Plex</a></section>
  <Problems list={h.problems} again={home.again} />
{:else if !h.connected}
  <section class="start"><Icon name="tv" /><h1>Connect Plex to begin</h1><a class="btn primary" href="/settings/plex">Connect Plex</a></section>
  {#if extras.error}<p class="bad" role="alert"><Icon name="triangle-alert" />{extras.error.text}</p>{/if}
{:else}
  <h1 class="state">
    {#if h.paused.includes('manual')}<Icon name="pause" /><span>Paused</span><button class="btn" type="button" disabled={!!work.busy} onclick={() => run('/api/processing/resume')}>Carry on</button>
    {:else if h.sends_left}<Icon name="arrow-right" /><span role="status">Sending to Plex, {h.sends_left} to go</span>
    {:else if h.problems.length}<Icon name="triangle-alert" class="warn" /><span>{h.problems.length === 1 ? 'Something needs you' : `${h.problems.length} things need you`}</span>
    {:else if !h.looked}<Icon name="clock" /><span>Reading your library</span>
    {:else}<Icon name="circle-check" class="good" /><span>All is well</span>{/if}
  </h1>
  <div class="homea">
    {#if last}
      <section class="hero">
        <a class="still" href={to(last, 'intro')} tabindex="-1" aria-hidden="true">{#key last.still}<Pic src={last.still} name={last.show} />{/key}</a>
        <div class="body">
          <p class="when">{last.playing ? 'Watching now' : `Watched ${ago(last.at)}`}</p>
          <h2>{last.show}</h2>
          {#if last.episode !== null}<p class="sub">{place(last)}{#if last.title}, {last.title}{/if}</p>{/if}
          <Bar skips={last.skips} duration={last.duration_ms} />
          <div class="rows">
            {#each KINDS as kind (kind)}
              <a class="row" href={to(last, kind)}>
                <span class={['key', kind, { off: !last.skips.some((s) => s.kind === kind) }]}></span>
                <b>{KIND[kind]}</b><span class="when">{span(last, kind)}</span>
                <Icon name="chevron-right" />
              </a>
            {/each}
          </div>
        </div>
      </section>
    {:else if h.looked}
      <section class="hero"><p class="empty">Nothing watched yet.</p></section>
    {/if}
    <div class="rest">
      <Problems list={h.problems} again={home.again} />
      {#if q}
        <a class="ask" href={to(q.episode, q.kind)}>
          {#key q.episode.id}<Pic src={q.episode.still} name={q.episode.show} />{/key}
          <span class="t"><b>{asking(q)}</b><small>{q.episode.show}{q.episode.episode === null ? '' : `, ${place(q.episode).toLowerCase()}`}</small></span>
          {#if asked.list.length > 1}<span class="count">{asked.list.length}</span>{:else}<Icon name="chevron-right" />{/if}
        </a>
      {/if}
      {#if h.sending === 'ask' && h.sure && !h.sends_left}
        <section class="ask plain"><span class="t"><b>{plural(h.sure, 'new skip')}</b><small>Ready for Plex</small></span><button class="btn primary" type="button" disabled={!!work.busy} onclick={() => run('/api/app/send-sure')}>Send</button></section>
      {/if}
      {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
      {#if before.length}
        <section><h2>Before that</h2>
          <ul class="tiles">
            {#each before as e (e.id)}<li><a href="/skip/{e.id}"><Pic src={e.still} name={e.show} lazy /><b>{e.show}</b><small>{short(e)}, {ago(e.at)}</small></a></li>{/each}
          </ul>
        </section>
      {/if}
    </div>
  </div>
{/if}
