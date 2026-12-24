<script lang="ts">
  import { api, post } from '../../lib/api';
  import { ago, day, plural } from '../../lib/format';
  import { route } from '../../lib/router.svelte';
  import type { Expert, Put, Settings } from '../../lib/types';
  import { inTurn, remote, task } from '../../lib/use.svelte';
  import Choice from '../../ui/Choice.svelte';
  import Field from '../../ui/Field.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Layer from '../../ui/Layer.svelte';
  import Parts from '../../ui/Parts.svelte';
  import Stepper from '../../ui/Stepper.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { s, put }: { s: Settings; put: Put } = $props();
  type Line = { ts: string; level: string; msg: string };
  type Backup = { filename: string; mtime: number; readable: boolean };
  type Files = { files: { name: string; backups: Backup[] }[] };
  type Message = { timestamp: string; source: string; title: string; status: string };
  const part = $derived(new URLSearchParams(route.search).get('part') ?? 'work');
  const page = remote<Expert>(() => '/api/app/settings/expert');
  const log = remote<{ lines: Line[] }>(() => (part === 'log' ? '/api/logs/history?limit=300' : null), () => (part === 'log' ? 10 : 0));
  const saved = remote<Files>(() => (part === 'backups' ? '/api/settings/backups' : null));
  const heard = remote<{ events: Message[] }>(() => (part === 'messages' ? '/api/webhooks/history' : null));
  const e = $derived(page.data);
  const work = task();
  const set = (change: Record<string, unknown>) => put(change).then(page.again);
  const level = (log_level: string) => inTurn(() => api('PUT', '/api/settings/log-level', { log_level })).then(page.again);
  const able = (name: string, on: boolean) => inTurn(() => post('/api/reprise/abilities', { name, on })).then(page.again);
  const seconds = (at: string) => Date.parse(at) / 1000;
  const STATUS: Record<string, string> = { completed: 'Done', failed: 'Failed', cancelled: 'Stopped', running: 'Working', pending: 'Waiting' };
  const LEVELS: [string, string][] = [['ERROR', 'Only errors'], ['WARNING', 'Warnings too'], ['INFO', 'Normal'], ['DEBUG', 'Everything']];
  let restore = $state<Backup | null>(null);
  const backups = $derived(saved.data?.files.find((f) => f.name === 'settings.json')?.backups);
  const when = (at: number) => `${day(at)}, ${new Date(at * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })}`;
  async function putBack() {
    if (await work.run('restore', () => post('/api/settings/backups/restore', { file: 'settings.json', backup: restore!.filename }))) location.assign('/settings');
  }
</script>

<Parts parts={[['work', 'Work'], ['limits', 'Limits'], ['abilities', 'Abilities'], ['log', 'Log'], ['backups', 'Backups'], ['messages', 'Messages']]} open={part} />
{#if page.error && !e}<p class="bad" role="alert"><Icon name="triangle-alert" />{page.error.text}</p>{/if}
{#if part === 'log'}
  {#if e}<Choice label="How much it writes" value={e.log_level} set={level} options={LEVELS} />{/if}
  <ol class="log" aria-label="Log">
    {#each [...(log.data?.lines ?? [])].reverse() as l, i (`${l.ts}${i}`)}<li class={l.level.toLowerCase()}><small>{l.ts.slice(5, 19)}{l.level === 'INFO' ? '' : `, ${l.level.toLowerCase()}`}</small>{l.msg}</li>{/each}
  </ol>
{:else if part === 'backups'}
  {#each backups ?? [] as b (b.filename)}
    <div class="fact"><Icon name="archive" /><b>{when(b.mtime)}</b><button class="btn" type="button" disabled={!b.readable || !!work.busy} onclick={() => (restore = b)}>Put back</button></div>
  {:else}{#if saved.data}<p class="empty">No backups yet.</p>{/if}{/each}
{:else if part === 'messages'}
  {#each heard.data?.events ?? [] as m, i (i)}
    <div class="fact"><Icon name="download" /><span class="t"><b>{m.title}</b><small>{m.source}, {ago(seconds(m.timestamp))}, {m.status}</small></span></div>
  {:else}{#if heard.data}<p class="empty">Nothing heard from Sonarr or Radarr yet.</p>{/if}{/each}
  {#if heard.data?.events.length}<button class="btn" type="button" disabled={!!work.busy} onclick={() => work.run('clear', () => api('DELETE', '/api/webhooks/history')).then(heard.again)}>Clear</button>{/if}
{:else if e}
  {#if part === 'work'}
    {#each e.jobs as j (j.id)}
      <div class="fact"><Icon name={j.status === 'failed' ? 'triangle-alert' : j.status === 'completed' ? 'circle-check' : 'clock'} class={j.status === 'failed' ? 'warn' : ''} /><span class="t"><b>{j.name}</b><small>{STATUS[j.status] ?? j.status}, {ago(seconds(j.at))}{j.files ? `, ${plural(j.files, 'file')}` : ''}</small>{#if j.error}<small>{j.error}</small>{/if}</span></div>
    {:else}<p class="empty">No work yet.</p>{/each}
  {:else if part === 'limits'}
    {#if e.workers !== null}<Stepper label="Files read at once" value={e.workers} min={1} max={16} set={(workers) => set({ workers })} />{/if}
    {#if s.gpu}<Stepper label="Graphics memory" value={e.gpu_memory} min={e.gpu_memory_range[0]} max={e.gpu_memory_range[1]} step={256} unit=" MB" set={(gpu_memory) => set({ gpu_memory })} /><p class="sub">{e.gpu_name}</p>{/if}
    {#if s.plex}<Field label="Plex's folder" value={e.plex_folder} placeholder="/plex" set={(database) => set({ plex: { database } })} />{/if}
  {:else if part === 'abilities'}
    {#each e.abilities as a (a.name)}<div class="able"><Switch label={a.title} on={a.on} set={(on) => able(a.name, on)} /><small>{a.text}</small></div>{/each}
  {/if}
{/if}
{#if work.failed && !restore}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}

{#if restore}
  <Layer title="Put these settings back?" close={() => (restore = null)}>
    <p>From {when(restore.mtime)}. The settings you have now are kept as a backup.</p>
    <button class="btn primary" type="button" disabled={!!work.busy} onclick={putBack}>Put back</button>
    {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
  </Layer>
{/if}
