<script lang="ts">
  import { post } from '../../lib/api';
  import { route } from '../../lib/router.svelte';
  import type { Settings } from '../../lib/types';
  import { task } from '../../lib/use.svelte';
  import Connect from '../../ui/Connect.svelte';
  import Copy from '../../ui/Copy.svelte';
  import Field from '../../ui/Field.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Layer from '../../ui/Layer.svelte';
  import Parts from '../../ui/Parts.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { s, put, again }: { s: Settings; put: (change: Record<string, unknown>) => Promise<void>; again: () => void } = $props();
  const plex = $derived(s.plex);
  const part = $derived(new URLSearchParams(route.search).get('part') ?? 'plex');
  const work = task();
  const hook = (app: string) => `${location.origin}/api/webhooks/${app}`;
  let secret = $state('');
  let renewing = $state(false);
  let missing = $state<string[]>([]);
  const reveal = () => work.run('secret', async () => void (secret = (await post<{ secret: string }>('/api/webhook-secret/reveal')).secret));
  const renew = () => work.run('secret', async () => void (secret = (await post<{ secret: string }>('/api/webhook-secret/regenerate')).secret));
  const look = () => work.run('look', async () => (await post(`/api/servers/${plex!.id}/refresh-libraries`), again()));

  // A folder pair he is still typing stays here until both sides are filled in.
  let extra = $state<{ plex: string; here: string } | null>(null);
  const pairs = $derived([...(plex?.folders ?? []), ...(extra ? [extra] : [])]);
  async function folder(i: number, change: Partial<{ plex: string; here: string }>) {
    const next = pairs.map((p, j) => (j === i ? { ...p, ...change } : { ...p }));
    if (!next[i]!.plex || !next[i]!.here) return void (extra = next[i]!);
    await put({ plex: { folders: next } });
    if (i >= (plex?.folders.length ?? 0) - 1) extra = null;
  }
  const drop = (i: number) => (i >= plex!.folders.length ? void (extra = null) : void work.run(`drop${i}`, () => put({ plex: { folders: plex!.folders.filter((_, j) => j !== i) } })));
</script>

{#if !plex}
  <Connect done={(list) => ((missing = list), again())} />
{:else}
  <Parts parts={[['plex', 'Plex'], ['folders', 'Folders'], ['sources', 'Sources']]} open={part} />
  {#each missing as line (line)}<p class="bad"><Icon name="folder" />{line}</p>{/each}
  {#if part === 'folders'}
    {#each pairs as p, i (i)}
      <div class="pairs"><Field label="In Plex" value={p.plex} placeholder="/tv" set={(v) => folder(i, { plex: v })} /><Field label="Here" value={p.here} placeholder="/media/tv" set={(v) => folder(i, { here: v })} />
        <button class="icon" type="button" aria-label="Remove {p.plex || 'this folder'}" disabled={!!work.busy} onclick={() => drop(i)}><Icon name="trash-2" /></button></div>
    {:else}<p class="empty">Plex and Reprise see the same folders.</p>{/each}
    {#if !extra}<button class="btn" type="button" onclick={() => (extra = { plex: '', here: '' })}><Icon name="plus" />Add a folder</button>{/if}
  {:else if part === 'sources'}
    <h3>Online</h3>
    <Switch label="Look up times online" on={s.online} set={(online) => put({ online })} />
    {#if s.online}<Field label="TheIntroDB key" value="" secret placeholder={s.introdb_key ? 'Saved' : 'None'} set={(introdb_key) => put({ introdb_key })} />{/if}
    <h3>Picture check</h3>
    <Switch label="Let a picture model check" on={s.vision.enabled} set={(enabled) => put({ vision: { enabled } })} />
    {#if s.vision.enabled}
      <Field label="Address" type="url" value={s.vision.base_url} set={(base_url) => put({ vision: { base_url } })} />
      <Field label="Model" value={s.vision.model} set={(model) => put({ vision: { model } })} />
    {/if}
    <h3>Sonarr and Radarr</h3>
    <button class="btn" type="button" disabled={!!work.busy} onclick={reveal}><Icon name="key-round" />Show the addresses</button>
  {:else}
    <Field label="Address" type="url" value={plex.url} set={(url) => put({ plex: { url } })} />
    {#if plex.url.startsWith('https')}<Switch label="Check its certificate" on={plex.verify_ssl} set={(verify_ssl) => put({ plex: { verify_ssl } })} />{/if}
    {#if renewing}<Connect renew done={() => ((renewing = false), again())} />{:else}<button class="btn" type="button" onclick={() => (renewing = true)}>Sign in at Plex again</button>{/if}
    <h3>Libraries</h3>
    {#each plex.libraries as l (l.id)}<Switch label={l.name} on={l.on} set={(on) => put({ plex: { libraries: { [l.id]: on } } })} />{/each}
    <button class="btn" type="button" disabled={!!work.busy} aria-busy={work.busy === 'look'} onclick={look}><Icon name="refresh-cw" />{work.busy === 'look' ? 'Looking' : 'Look for new ones'}</button>
  {/if}
  {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
{/if}

{#if secret}
  <Layer title="Sonarr and Radarr" close={() => (secret = '')}>
    <Copy label="Sonarr" text={hook('sonarr')} />
    <Copy label="Radarr" text={hook('radarr')} />
    <Copy label="Password" text={secret} />
    <p class="sub">A new password stops the old one at once.</p>
    <button class="btn" type="button" disabled={!!work.busy} onclick={renew}><Icon name="refresh-cw" />New password</button>
    {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
  </Layer>
{/if}
