<script lang="ts">
  import { api, post } from '../../lib/api';
  import { setTheme, theme, THEMES } from '../../lib/theme.svelte';
  import type { Me } from '../../lib/types';
  import { remote, task } from '../../lib/use.svelte';
  import Copy from '../../ui/Copy.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Layer from '../../ui/Layer.svelte';
  import { route } from '../../lib/router.svelte';
  import Parts from '../../ui/Parts.svelte';

  let { me }: { me: Me } = $props();
  const part = $derived(new URLSearchParams(route.search).get('part') ?? 'colours');
  type Key = { id: string; name: string; revoked: boolean };
  const keys = remote<Key[]>(() => '/api/reprise/clients');
  const work = task();
  let old = $state('');
  let fresh = $state('');
  let changed = $state(false);
  let name = $state('');
  let made = $state<{ name: string; secret: string } | null>(null);
  async function password(e: SubmitEvent) {
    e.preventDefault();
    changed = await work.run('password', () => post('/api/account/password', { current_password: old, new_password: fresh }));
    if (changed) old = fresh = '';
  }
  const leave = () => work.run('leave', () => post('/api/auth/logout')).then((ok) => ok && location.assign('/'));
  async function add(e: SubmitEvent) {
    e.preventDefault();
    if (await work.run('add', async () => void (made = await post('/api/reprise/clients', { name: name.trim() })))) name = '';
    keys.again();
  }
  const remove = (key: Key) => work.run(key.id, () => api('DELETE', `/api/reprise/clients/${key.id}`)).then(keys.again);
</script>

<Parts parts={[['colours', 'Colours'], ['account', 'Account'], ['keys', 'Other apps']]} open={part} />
{#if part === 'account'}
  {#if !me.external}
    <form class="stack" onsubmit={password}>
      <input hidden autocomplete="username" value={me.username ?? ''} />
      <label class="field"><b>Password now</b><span class="in"><input type="password" autocomplete="current-password" required bind:value={old} /></span></label>
      <label class="field"><b>New password</b><span class="in"><input type="password" autocomplete="new-password" minlength="8" required bind:value={fresh} /></span></label>
      <div class="line"><button class="btn" disabled={!!work.busy || !old || !fresh}>Change password</button><span role="status">{changed ? 'Changed' : ''}</span></div>
    </form>
    <h3>{me.username}</h3>
    <button class="btn" type="button" disabled={!!work.busy} onclick={leave}><Icon name="lock" />Sign out</button>
  {:else}<p class="empty">You sign in through your proxy.</p>{/if}
{:else if part === 'keys'}
  {#each keys.data?.filter((k) => !k.revoked) ?? [] as k (k.id)}
    <div class="fact"><Icon name="key-round" /><b>{k.name}</b><button class="btn" type="button" disabled={!!work.busy} onclick={() => remove(k)}>Remove</button></div>
  {:else}<p class="empty">No other app has a key.</p>{/each}
  <form class="field" onsubmit={add}><b>New key for</b><span class="in"><input bind:value={name} maxlength="128" placeholder="Marquee" aria-label="Name of the app" /><button class="btn" disabled={!name.trim() || !!work.busy}>Make</button></span></form>
{:else}
  <div class="sws" role="radiogroup" aria-label="Colours">
    <button class="sw" type="button" role="radio" aria-checked={theme.choice === 'auto'} onclick={() => setTheme('auto')}><span class="scene two"><i data-theme="lucent-dark"></i><i data-theme="lucent-light"></i></span><small>Follow my device</small></button>
    {#each THEMES as t (t.id)}<button class="sw" type="button" role="radio" aria-checked={theme.choice === t.id} onclick={() => setTheme(t.id)}><span class="scene" data-theme={t.id}><i></i><i></i><i></i></span><small>{t.name}{t.light && THEMES.some((o) => o.name === t.name && !o.light) ? ' light' : ''}</small></button>{/each}
  </div>
  <p class="ver">Reprise {me.version}</p>
{/if}
{#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}

{#if made}
  <Layer title="Key for {made.name}" close={() => (made = null)}><Copy label="Shown only now" text={made.secret} /></Layer>
{/if}
