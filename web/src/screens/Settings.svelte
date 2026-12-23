<script lang="ts">
  import { patch } from '../lib/api';
  import { back } from '../lib/router.svelte';
  import { theme, THEMES } from '../lib/theme.svelte';
  import { remote } from '../lib/use.svelte';
  import type { Me, Settings } from '../lib/types';
  import Icon from '../ui/Icon.svelte';
  import TroubleBox from '../ui/Trouble.svelte';
  import Alerts from './settings/Alerts.svelte';
  import App from './settings/App.svelte';
  import Expert from './settings/Expert.svelte';
  import Plex from './settings/Plex.svelte';
  import Skips from './settings/Skips.svelte';
  import Times from './settings/Times.svelte';

  let { group, me }: { group: string; me: Me } = $props();
  const page = remote<Settings>(() => '/api/app/settings');
  const s = $derived(page.data);
  /** Every change goes at once; what the server keeps comes back and is what the page shows. */
  const put = async (change: Record<string, unknown>) => void (page.data = await patch<Settings>('/api/app/settings', change));
  const SEND = { never: 'Nothing goes to Plex', ask: 'To Plex when you say so', auto: 'Sure ones go to Plex', some: 'Some go to Plex by themselves' };
  const WATCH = { never: 'Always', transcodes: 'Not while Plex converts', any: 'Not while someone watches' };
  const groups = $derived(
    s && [
      { id: 'skips', icon: 'skip-forward', name: 'Skips', now: SEND[s.send] },
      { id: 'plex', icon: 'server', name: 'Plex and sources', now: s.plex?.name ?? 'Not connected' },
      { id: 'times', icon: 'clock', name: 'When it works', now: WATCH[s.watching] },
      { id: 'alerts', icon: 'bell', name: 'Alerts', now: s.alerts || s.phone.enabled ? 'On' : 'Off' },
      { id: 'app', icon: 'palette', name: 'This app', now: theme.choice === 'auto' ? 'Follows your device' : (THEMES.find((t) => t.id === theme.choice)?.name ?? '') },
      { id: 'expert', icon: 'wrench', name: 'Expert', now: '' },
    ],
  );
  const open = $derived(groups?.some((g) => g.id === group) ? group : 'skips');
</script>

{#if page.error && !s}<TroubleBox trouble={page.error} retry={page.again} />
{:else if !s || !groups}<div class="skeleton" aria-busy="true" aria-label="Loading"><div class="shape head"></div><div class="shape tall"></div></div>
{:else}
  <div class={['settings', { inside: !!group }]}>
    <nav aria-label="Settings">
      <h1>Settings</h1>
      {#each groups as g (g.id)}
        <a href="/settings/{g.id}" data-peer={group ? '' : undefined} class={{ expert: g.id === 'expert' }} aria-current={open === g.id ? 'page' : undefined}><Icon name={g.icon} /><span class="t"><b>{g.name}</b>{#if g.now}<small>{g.now}</small>{/if}</span><Icon name="chevron-right" /></a>
      {/each}
    </nav>
    <section class="panel">
      <button class="crumb" type="button" onclick={() => back('/settings')}><Icon name="chevron-left" />Settings</button>
      <h2>{groups.find((g) => g.id === open)?.name}</h2>
      {#if open === 'skips'}<Skips {s} {put} />
      {:else if open === 'plex'}<Plex {s} {put} again={page.again} />
      {:else if open === 'times'}<Times {s} {put} />
      {:else if open === 'alerts'}<Alerts {s} {put} />
      {:else if open === 'app'}<App {me} />
      {:else}<Expert {s} {put} />{/if}
    </section>
  </div>
{/if}
