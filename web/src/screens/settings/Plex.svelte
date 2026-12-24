<script lang="ts">
  import { post } from '../../lib/api';
  import { route } from '../../lib/router.svelte';
  import type { Extras, Put, Settings, Tell } from '../../lib/types';
  import { inTurn, task } from '../../lib/use.svelte';
  import Connect from '../../ui/Connect.svelte';
  import Copy from '../../ui/Copy.svelte';
  import Field from '../../ui/Field.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Layer from '../../ui/Layer.svelte';
  import Pairs from '../../ui/Pairs.svelte';
  import Parts from '../../ui/Parts.svelte';
  import Switch from '../../ui/Switch.svelte';
  import Others from './Others.svelte';

  let { s, put, again, x, tell, fresh }: { s: Settings; put: Put; again: () => Promise<void>; x: Extras | null; tell: Tell; fresh: () => Promise<void> } = $props();
  const plex = $derived(s.plex);
  const part = $derived(new URLSearchParams(route.search).get('part') ?? 'plex');
  const work = task();
  const hook = (app: string) => `${location.origin}/api/webhooks/${app}`;
  let secret = $state('');
  let renewing = $state(false);
  let missing = $state<string[]>([]);
  const reveal = () => work.run('secret', async () => void (secret = (await post<{ secret: string }>('/api/webhook-secret/reveal')).secret));
  const renew = () => work.run('secret', async () => void (secret = (await post<{ secret: string }>('/api/webhook-secret/regenerate')).secret));
  const look = () => {
    const path = `/api/servers/${plex!.id}/refresh-libraries`;
    void work.run('look', () => inTurn(async () => (await post(path), await again())));
  };
</script>

<!-- Emby, Jellyfin and the sources of times need no Plex server; only the folders do. -->
<Parts parts={[['plex', 'Plex'], ...(plex ? [['folders', 'Folders'] as [string, string]] : []), ['sources', 'Sources'], ['others', 'More servers']]} open={part} />
{#each missing as line (line)}<p class="bad"><Icon name="folder" />{line}</p>{/each}
{#if part === 'others'}
  {#if x}<Others {x} {tell} again={fresh} />{/if}
{:else if part !== 'sources' && !plex}
  <Connect done={(list) => ((missing = list), again())} />
{:else}
  {#if part === 'folders'}
    <Pairs list={plex!.folders} there="In Plex" hints={['/tv', '/media/tv']} none="Plex and Reprise see the same folders." save={(edit) => put(() => ({ plex: { folders: edit(s.plex!.folders), were: s.plex!.folders } }))} />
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
    <Field label="Address" type="url" value={plex!.url} set={(url) => put({ plex: { url } })} />
    {#if plex!.url.startsWith('https')}<Switch label="Check its certificate" on={plex!.verify_ssl} set={(verify_ssl) => put({ plex: { verify_ssl } })} />{/if}
    {#if renewing}<Connect renew done={() => ((renewing = false), again())} />{:else}<button class="btn" type="button" onclick={() => (renewing = true)}>Sign in at Plex again</button>{/if}
    <h3>Libraries</h3>
    {#each plex!.libraries as l (l.id)}<Switch label={l.name} on={l.on} set={(on) => put({ plex: { libraries: { [l.id]: on } } })} />{/each}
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
