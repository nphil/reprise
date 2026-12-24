<script lang="ts">
  import { api, patch } from '../lib/api';
  import { back } from '../lib/router.svelte';
  import { theme, THEMES } from '../lib/theme.svelte';
  import { inTurn, remote } from '../lib/use.svelte';
  import { stands } from '../lib/extras';
  import type { Extras, Me, Put, Settings, Tell } from '../lib/types';
  import Icon from '../ui/Icon.svelte';
  import TroubleBox from '../ui/Trouble.svelte';
  import Alerts from './settings/Alerts.svelte';
  import App from './settings/App.svelte';
  import Expert from './settings/Expert.svelte';
  import Helpers from './settings/Helpers.svelte';
  import Loudness from './settings/Loudness.svelte';
  import Plex from './settings/Plex.svelte';
  import Previews from './settings/Previews.svelte';
  import Scans from './settings/Scans.svelte';
  import Skips from './settings/Skips.svelte';
  import Times from './settings/Times.svelte';

  let { group, me }: { group: string; me: Me } = $props();
  const page = remote<Settings>(() => '/api/app/settings');
  const s = $derived(page.data);
  const extras = remote<Extras>(() => '/api/app/extras', () => (group === 'helpers' ? 10 : 0));
  const x = $derived(extras.data);
  const tell: Tell = (method, path, body) =>
    inTurn(async () => void (extras.data = await api<Extras>(method, `/api/app/extras${path}`, typeof body === 'function' ? body() : body)));
  const now = $derived(x && stands(x));
  /** Every change goes in the order it was made; what the server keeps comes back and is what the page shows. */
  const put: Put = (change) =>
    inTurn(async () => void (page.data = await patch<Settings>('/api/app/settings', typeof change === 'function' ? change() : change)));
  const SEND = { never: 'Nothing goes to Plex', ask: 'To Plex when you say so', auto: 'Sure ones go to Plex', some: 'Some go to Plex by themselves' };
  const WATCH = { never: 'Always', transcodes: 'Not while Plex converts', any: 'Not while someone watches' };
  const groups = $derived(
    s && [
      { id: 'skips', icon: 'skip-forward', name: 'Skips', now: SEND[s.send] },
      { id: 'plex', icon: 'server', name: 'Servers and sources', now: [s.plex?.name ?? 'Plex is not connected', ...(x?.others.map((o) => o.name) ?? [])].join(', ') },
      { id: 'times', icon: 'clock', name: 'When it works', now: WATCH[s.watching] },
      { id: 'alerts', icon: 'bell', name: 'Alerts', now: s.alerts || s.phone.enabled ? 'On' : 'Off' },
      { id: 'app', icon: 'palette', name: 'This app', now: theme.choice === 'auto' ? 'Follows your device' : (THEMES.find((t) => t.id === theme.choice)?.name ?? '') },
      { id: 'previews', icon: 'layers', name: 'Preview pictures', now: now?.previews ?? '' },
      { id: 'loudness', icon: 'volume-2', name: 'Loudness', now: now?.loudness ?? '' },
      { id: 'scans', icon: 'calendar-clock', name: 'Scheduled scans', now: now?.scans ?? '' },
      { id: 'helpers', icon: 'monitor', name: 'Helper machines', now: now?.helpers ?? '' },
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
        <a href="/settings/{g.id}" data-peer={group ? '' : undefined} class={{ apart: g.id === 'previews' || g.id === 'expert', expert: g.id === 'expert' }} aria-current={open === g.id ? 'page' : undefined}><Icon name={g.icon} /><span class="t"><b>{g.name}</b>{#if g.now}<small>{g.now}</small>{/if}</span><Icon name="chevron-right" /></a>
      {/each}
    </nav>
    <section class="panel">
      <button class="crumb" type="button" onclick={() => back('/settings')}><Icon name="chevron-left" />Settings</button>
      <h2>{groups.find((g) => g.id === open)?.name}</h2>
      {#if open === 'skips'}<Skips {s} {put} />
      {:else if open === 'plex'}<Plex {s} {put} again={page.again} {x} {tell} fresh={extras.again} />
      {:else if open === 'times'}<Times {s} {put} />
      {:else if open === 'alerts'}<Alerts {s} {put} />
      {:else if open === 'app'}<App {me} />
      {:else if open !== 'expert'}
        {#if x}
          {#if open === 'previews'}<Previews {x} {tell} />{:else if open === 'loudness'}<Loudness {x} {tell} />{:else if open === 'scans'}<Scans {x} {tell} />{:else}<Helpers {x} {tell} again={extras.again} />{/if}
        {:else if extras.error}<TroubleBox trouble={extras.error} retry={extras.again} />
        {:else}<div class="skeleton" aria-busy="true" aria-label="Loading"><div class="shape"></div></div>{/if}
      {:else}<Expert {s} {put} />{/if}
    </section>
  </div>
{/if}
