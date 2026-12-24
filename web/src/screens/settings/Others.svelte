<script lang="ts">
  import { api, get, post } from '../../lib/api';
  import { plural } from '../../lib/format';
  import type { Extras, Other, Tell } from '../../lib/types';
  import { inTurn, task } from '../../lib/use.svelte';
  import Choice from '../../ui/Choice.svelte';
  import Field from '../../ui/Field.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Layer from '../../ui/Layer.svelte';
  import More from '../../ui/More.svelte';
  import Pairs from '../../ui/Pairs.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { x, tell, again }: { x: Extras; tell: Tell; again: () => Promise<void> } = $props();
  const work = task();
  const blank = { type: 'jellyfin', url: '', username: '', password: '' };
  let id = $state('');
  let adding = $state(false);
  let form = $state({ ...blank });
  /** How many of the server's own settings keep it from showing the pictures; null before he asks. */
  let wrong = $state<number | null>(null);
  const NAMES: Record<string, string> = { emby: 'Emby', jellyfin: 'Jellyfin' };
  const o = $derived(x.others.find((s) => s.id === id));
  const put = (change: Record<string, unknown>) => tell('PATCH', `/servers/${id}`, change);
  const open = (s: Other) => ((wrong = null), (id = s.id));
  async function add(e: SubmitEvent) {
    e.preventDefault();
    if (!(await work.run('add', () => tell('POST', '/servers', form)))) return;
    form = { ...blank };
    history.back();
  }
  const check = () => work.run('check', async () => void (wrong = (await get<{ fixable_count: number }>(`/api/servers/${id}/health-check`)).fixable_count));
  const fix = () => work.run('check', async () => (await post(`/api/servers/${id}/health-check/apply`), (wrong = (await get<{ fixable_count: number }>(`/api/servers/${id}/health-check`)).fixable_count)));
  const look = () => {
    const path = `/api/servers/${id}/refresh-libraries`;
    void work.run('look', () => inTurn(async () => (await post(path), await again())));
  };
  async function remove() {
    const path = `/api/servers/${id}`;
    if (await work.run('remove', () => inTurn(async () => (await api('DELETE', path), await again())))) history.back();
  }
</script>

{#each x.others as s (s.id)}
  <button class="go" type="button" onclick={() => open(s)}><Icon name="server" /><span class="t"><b>{s.name}</b><small>{NAMES[s.type]}{s.on ? '' : ', off'}</small></span><Icon name="chevron-right" /></button>
{:else}<p class="empty">They get preview pictures. Skips go only to Plex.</p>{/each}
<button class="btn" type="button" onclick={() => (adding = true)}><Icon name="plus" />Add a server</button>

{#if adding}
  <Layer title="Add a server" close={() => (adding = false)}>
    <form class="stack" onsubmit={add}>
      <Choice label="Which one" value={form.type} options={[['jellyfin', 'Jellyfin'], ['emby', 'Emby']]} set={async (type) => void (form.type = type)} />
      <label class="field"><b>Address</b><span class="in"><input type="url" required placeholder="http://192.168.1.10:8096" autocapitalize="none" spellcheck="false" bind:value={form.url} /></span></label>
      <label class="field"><b>Name you sign in with</b><span class="in"><input required autocomplete="off" autocapitalize="none" spellcheck="false" bind:value={form.username} /></span></label>
      <label class="field"><b>Password</b><span class="in"><input type="password" autocomplete="off" bind:value={form.password} /></span></label>
      <button class="btn primary" disabled={!!work.busy || !form.url || !form.username} aria-busy={!!work.busy}>{work.busy ? 'Connecting' : 'Connect'}</button>
    </form>
    {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
  </Layer>
{:else if o}
  <Layer title={o.name} close={() => (id = '')}>
    <Switch label="On" on={o.on} set={(on) => put({ on })} />
    {#if o.on}
      <h3>Libraries</h3>
      {#each o.libraries as l (l.id)}<Switch label={l.name} on={l.on} set={(on) => put({ libraries: { [l.id]: on } })} />{:else}<p class="empty">None yet.</p>{/each}
      <button class="btn" type="button" disabled={!!work.busy} aria-busy={work.busy === 'look'} onclick={look}><Icon name="refresh-cw" />{work.busy === 'look' ? 'Looking' : 'Look for new ones'}</button>
      <h3>Ready for the pictures</h3>
      <div class="line">
        {#if wrong === null}<button class="btn" type="button" disabled={!!work.busy} onclick={check}>{work.busy === 'check' ? 'Checking' : 'Check'}</button>
        {:else if wrong}<span>{plural(wrong, 'setting')} in {NAMES[o.type]} should change</span><button class="btn" type="button" disabled={!!work.busy} onclick={fix}>{work.busy === 'check' ? 'Changing' : 'Change them'}</button>
        {:else}<span class="ok" role="status"><Icon name="check" />All set</span>{/if}
      </div>
      <More>
        <Field label="Address" type="url" value={o.url} set={(url) => put({ url })} />
        {#if o.url.startsWith('https')}<Switch label="Check its certificate" on={o.verify_ssl} set={(verify_ssl) => put({ verify_ssl })} />{/if}
        <h3>Folders</h3>
        <Pairs list={o.folders} there="In {NAMES[o.type]}" hints={['/tv', '/media/tv']} none="Both see the same folders." save={(edit) => { const to = o.id; return tell('PATCH', `/servers/${to}`, () => { const were = x.others.find((s) => s.id === to)!.folders; return { folders: edit(were), were }; }); }} />
        <button class="btn" type="button" disabled={!!work.busy} onclick={remove}><Icon name="trash-2" />Remove this server</button>
      </More>
    {/if}
    {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
  </Layer>
{/if}
