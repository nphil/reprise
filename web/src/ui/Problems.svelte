<script lang="ts">
  import { post } from '../lib/api';
  import { go } from '../lib/router.svelte';
  import type { Problem } from '../lib/types';
  import { task } from '../lib/use.svelte';
  import Icon from './Icon.svelte';

  /** What needs him, each with the one button that helps. */
  let { list, again }: { list: Problem[]; again: () => void } = $props();
  const work = task();
  const settle = (p: Problem) => work.run(p.id, () => post('/api/app/settle', { id: p.id }));
  async function act(p: Problem) {
    if (!(await settle(p))) return;
    if (p.episode) go(`/skip/${encodeURIComponent(p.episode)}`);
    else again();
  }
</script>

{#each list as p (p.id)}
  <section class="needs"><Icon name="triangle-alert" /><span class="t"><b>{p.title}</b><small>{p.text}</small></span>
    <button class="btn" type="button" disabled={!!work.busy} onclick={() => act(p)}>{p.do === 'carry_on' ? 'Carry on' : p.do === 'look' ? 'Look' : 'OK'}</button>
  </section>
{/each}
{#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
