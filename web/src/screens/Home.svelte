<script lang="ts">
  import { clock, KIND, KINDS, place, toEnd } from '../lib/format';
  import { remote } from '../lib/use.svelte';
  import type { Episode, Home, Kind } from '../lib/types';
  import Bar from '../ui/Bar.svelte';
  import Icon from '../ui/Icon.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  let { layout = 'a' }: { layout?: string } = $props();
  let again = $state(0);
  const home = remote<Home>(() => '/api/app/home', () => again);
  const h = $derived(home.data);
  const to = (e: Episode, kind: Kind) => `/skip/${e.id}?kind=${kind}`;
  const span = (e: Episode, kind: Kind) => {
    const s = e.skips.find((x) => x.kind === kind);
    return !s ? 'No skip' : `${clock(s.start_ms)} to ${toEnd(s.end_ms, e.duration_ms) ? 'the end' : clock(s.end_ms)}`;
  };
</script>

{#snippet rows(e: Episode)}
  {#each KINDS as kind (kind)}
    {const s = $derived(e.skips.find((x) => x.kind === kind))}
    <a class="row" href={to(e, kind)}>
      <span class={["key", kind, { off: !s }]}></span>
      <b>{KIND[kind]}</b><span class="when">{span(e, kind)}</span>
      <Icon name="chevron-right" />
    </a>
  {/each}
{/snippet}

{#if home.error && !h}<TroubleBox trouble={home.error} retry={() => again++} />
{:else if !h}<div class="skeleton" aria-busy="true" aria-label="Loading"><div class="shape head"></div><div class="shape tall"></div><div class="shape"></div></div>
{:else if layout === 'a'}
  <h1 class={['state', { bad: h.status.bad }]}><Icon name={h.status.bad ? 'triangle-alert' : 'circle-check'} /><span>{h.status.text}</span>{#if h.status.to}<a class="btn" href={h.status.to}>Open</a>{/if}</h1>
  <div class="homea">
    {#if h.last}
      <section class="hero">
        <div class="still"><img src={h.last.still} alt="" /></div>
        <div class="body">
          <p class="when">{h.watching ? 'Watching now' : `Watched ${h.last.when}`}</p>
          <h2>{h.last.show}</h2>
          <p class="sub">{place(h.last)}{#if h.last.title}, {h.last.title}{/if}</p>
          <Bar skips={h.last.skips} duration={h.last.duration_ms} />
          <div class="rows">{@render rows(h.last)}</div>
        </div>
      </section>
    {/if}
    <div class="rest">
      {#if h.questions[0]}
        {const q = $derived(h.questions[0])}
        <a class="ask" href={to(q.episode, q.kind)}>
          <img src={q.episode.still} alt="" />
          <span class="t"><b>Is this {q.kind === 'intro' ? 'the intro' : 'where the credits are'}?</b><small>{q.episode.show}, {place(q.episode).toLowerCase()}</small></span>
          <span class="count">{h.questions.length}</span>
        </a>
      {/if}
      {#if h.before.length}
        <section><h2>Before that</h2>
          <ul class="tiles">
            {#each h.before as e (e.id)}<li><a href={to(e, 'intro')}><img src={e.still} alt="" loading="lazy" /><b>{e.show}</b><small>S{e.season} E{e.episode}, {e.when}</small></a></li>{/each}
          </ul>
        </section>
      {/if}
    </div>
  </div>
{:else}
  <h1 class="big">Watched</h1>
  <div class="feed">
    {#each [...(h.last ? [h.last] : []), ...h.before] as e (e.id)}
      {const asks = $derived(h.questions.find((q) => q.episode.id === e.id))}
      <article>
        <img src={e.still} alt="" />
        <div class="body">
          <p class="when">{e === h.last && h.watching ? 'Now' : e.when}</p>
          <h2>{e.show}</h2><p class="sub">{place(e)}</p>
          <Bar skips={e.skips} duration={e.duration_ms} />
          <div class="pills">
            {#each KINDS as kind (kind)}<a class="btn" href={to(e, kind)}><span class={["key", kind, { off: !e.skips.some((s) => s.kind === kind) }]}></span>{asks?.kind === kind ? `${KIND[kind]}?` : KIND[kind]}</a>{/each}
          </div>
        </div>
      </article>
    {/each}
  </div>
{/if}
