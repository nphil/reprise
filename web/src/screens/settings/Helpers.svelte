<script lang="ts">
  import { api } from '../../lib/api';
  import { STATES } from '../../lib/extras';
  import type { Extras, Pair, Tell } from '../../lib/types';
  import { task } from '../../lib/use.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Layer from '../../ui/Layer.svelte';
  import More from '../../ui/More.svelte';
  import Pairs from '../../ui/Pairs.svelte';
  import Stepper from '../../ui/Stepper.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { x, tell, again }: { x: Extras; tell: Tell; again: () => void } = $props();
  const work = task();
  let id = $state('');
  let adding = $state(false);
  let url = $state('');
  let key = $state('');
  const h = $derived(x.helpers.find((n) => n.id === id));
  const node = (change: Record<string, unknown>) => api('PUT', `/api/nodes/${id}`, change).then(again);
  const folders = (list: Pair[]) => node({ path_mappings: list.map((p) => ({ app_prefix: p.here, node_prefix: p.plex })) });
  async function add(e: SubmitEvent) {
    e.preventDefault();
    if (!(await work.run('add', () => tell('POST', '/helpers', { url: url.trim(), key: key.trim() })))) return;
    url = key = '';
    history.back();
  }
  const remove = async () => (await work.run('remove', () => tell('DELETE', `/helpers/${id}`))) && history.back();
</script>

{#each x.helpers as n (n.id)}
  <button class="go" type="button" onclick={() => (id = n.id)}><Icon name="server" /><span class="t"><b>{n.name}</b><small>{STATES[n.state] ?? n.state}</small></span><Icon name="chevron-right" /></button>
{:else}<p class="empty">Another computer can share the work.</p>{/each}
<button class="btn" type="button" onclick={() => (adding = true)}><Icon name="plus" />Add a machine</button>

{#if adding}
  <Layer title="Add a machine" close={() => (adding = false)}>
    <form class="stack" onsubmit={add}>
      <label class="field"><b>Address</b><span class="in"><input type="url" required placeholder="http://192.168.1.30:8787" autocapitalize="none" spellcheck="false" bind:value={url} /></span></label>
      <label class="field"><b>Key</b><span class="in"><input type="password" autocomplete="off" required placeholder="Shown on that machine" bind:value={key} /></span></label>
      <button class="btn primary" disabled={!!work.busy || !url || !key} aria-busy={!!work.busy}>{work.busy ? 'Connecting' : 'Connect'}</button>
    </form>
    {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
  </Layer>
{:else if h}
  <Layer title={h.name} close={() => (id = '')}>
    {#if h.on && h.state !== 'ready' && h.state !== 'checking'}<p class="bad"><Icon name="triangle-alert" />{h.reason || STATES[h.state]}</p>{/if}
    <Switch label="On" on={h.on} set={(enabled) => node({ enabled })} />
    {#if h.works}<Stepper label="Files at once" value={h.files} min={0} max={16} set={(files) => tell('PATCH', `/helpers/${id}`, { files })} />{/if}
    {#if h.writes}<Switch label="Writes the skips to Plex" on={h.writing} set={(writing) => tell('PATCH', `/helpers/${id}`, { writing })} />{/if}
    <More>
      {#if h.works}<h3>Folders</h3><Pairs list={h.folders.map((f) => ({ plex: f.node_prefix, here: f.app_prefix }))} there="On {h.name}" hints={['/tv', '/media/tv']} none="Both see the same folders." save={folders} />{/if}
      <button class="btn" type="button" disabled={!!work.busy} onclick={remove}><Icon name="trash-2" />Remove this machine</button>
    </More>
    {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
  </Layer>
{/if}
