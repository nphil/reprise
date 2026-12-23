<script lang="ts">
  import { Failed, get, post } from '../lib/api';
  import { task } from '../lib/use.svelte';
  import Icon from './Icon.svelte';
  import Switch from './Switch.svelte';

  /** From nothing to a connected Plex: sign in, the server, the libraries. With `renew` only the sign-in, for a server
   * that is connected already. `done` gets a sentence for each folder Reprise can't see. */
  let { renew = false, done }: { renew?: boolean; done: (missing: string[]) => void } = $props();
  type Server = { id: string; name: string; url: string | null };
  type Row = { id: string; name: string; on: boolean };
  let step = $state<'start' | 'waiting' | 'servers' | 'libraries'>('start');
  let address = $state('');
  let servers = $state<Server[]>([]);
  let server = $state({ name: '', url: '' });
  let rows = $state<Row[]>([]);
  let typed = $state('');
  const work = task();
  let alive = true;
  $effect(() => () => void (alive = false));

  async function signIn() {
    // Opened now, inside the tap: a phone blocks a window that opens later.
    const tab = window.open('', '_blank');
    const ok = await work.run('sign', async () => {
      const pin = await post<{ id: number; auth_url: string }>('/api/plex/auth/pin');
      address = pin.auth_url;
      if (tab) tab.location.href = pin.auth_url;
      step = 'waiting';
      const until = Date.now() + 10 * 60000;
      for (;;) {
        await new Promise((r) => setTimeout(r, 2000));
        if (!alive || step !== 'waiting') return;
        if (Date.now() > until) throw new Failed({ text: 'Plex did not hear from you in time.', status: 0 });
        if ((await get<{ authenticated: boolean }>(`/api/plex/auth/pin/${pin.id}`)).authenticated) break;
      }
      tab?.close();
      if (renew) {
        await post('/api/app/plex/renew');
        return done([]);
      }
      servers = (await get<{ servers: Server[] }>('/api/app/plex/servers')).servers;
      step = 'servers';
    });
    if (!ok) {
      tab?.close();
      if (step === 'waiting') step = 'start';
      return;
    }
    const open = servers.filter((s) => s.url);
    if (step === 'servers' && open.length === 1) await pick(open[0]!.name, open[0]!.url!);
  }
  const pick = (name: string, url: string) =>
    work.run(url, async () => {
      const found = (await post<{ libraries: Omit<Row, 'on'>[] }>('/api/app/plex/libraries', { url })).libraries;
      server = { name, url };
      rows = found.map((l) => ({ ...l, on: true }));
      step = 'libraries';
    });
  const finish = () =>
    work.run('finish', async () => {
      const { missing } = await post<{ missing: string[] }>('/api/app/plex/connect', { ...server, libraries: rows.filter((r) => r.on).map((r) => r.id) });
      done(missing);
    });
</script>

<div class="connect">
  {#if step === 'start'}<button class="btn primary" type="button" disabled={!!work.busy} aria-busy={!!work.busy} onclick={signIn}>{renew ? 'Sign in at Plex again' : 'Sign in at Plex'}</button>
  {:else if step === 'waiting'}
    <p role="status">Waiting for Plex</p>
    <div class="keys"><a class="btn" href={address} target="_blank" rel="noopener">Open Plex</a><button class="btn" type="button" onclick={() => (step = 'start')}>Cancel</button></div>
  {:else if step === 'servers'}
    <h2>Which server?</h2>
    <div class="opts">
      {#each servers as s (s.id)}<button type="button" disabled={!s.url || !!work.busy} aria-busy={work.busy === s.url} onclick={() => pick(s.name, s.url!)}><Icon name="server" /><span class="t"><b>{s.name}</b>{#if !s.url}<small>Does not answer</small>{/if}</span><Icon name="chevron-right" /></button>{/each}
    </div>
    <form class="field" onsubmit={(e) => (e.preventDefault(), void pick('Plex', typed.trim()))}><b>Or type its address</b>
      <span class="in"><input type="url" bind:value={typed} placeholder="http://192.168.1.10:32400" autocapitalize="none" spellcheck="false" aria-label="Address of the server" /><button class="btn" disabled={!typed.trim() || !!work.busy}>Connect</button></span></form>
  {:else}
    <h2>Which libraries?</h2>
    {#each rows as r (r.id)}<Switch label={r.name} on={r.on} set={async (on) => void (r.on = on)} />{/each}
    <button class="btn primary" type="button" disabled={!!work.busy || !rows.some((r) => r.on)} aria-busy={work.busy === 'finish'} onclick={finish}>{work.busy === 'finish' ? 'Connecting' : 'Done'}</button>
  {/if}
  {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
</div>
