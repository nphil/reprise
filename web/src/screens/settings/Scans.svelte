<script lang="ts">
  import { when } from '../../lib/extras';
  import type { Extras, Scan, Tell } from '../../lib/types';
  import { api, troubleOf } from '../../lib/api';
  import { task } from '../../lib/use.svelte';
  import Choice from '../../ui/Choice.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Layer from '../../ui/Layer.svelte';
  import Make from '../../ui/Make.svelte';
  import More from '../../ui/More.svelte';
  import Switch from '../../ui/Switch.svelte';
  import Week from '../../ui/Week.svelte';

  let { x, tell }: { x: Extras; tell: Tell } = $props();
  const work = task();
  const previews = $derived(x.previews.servers.some((s) => s.on));
  const loudness = $derived(!!x.loudness?.on);
  let id = $state('');
  const scan = $derived(x.scans.find((s) => s.id === id));
  const put = (change: Partial<Scan>) => tell('PATCH', `/scans/${id}`, change);
  let refused = $state('');
  /** A time typed in the box; a refused one goes back to what is saved. */
  async function time(input: HTMLInputElement, key: 'time' | 'stop') {
    if (!input.value) return;
    const at = id;
    refused = '';
    try {
      await put({ [key]: input.value });
    } catch (error) {
      refused = troubleOf(error).text;
      input.value = x.scans.find((s) => s.id === at)?.[key] ?? '';
    }
  }
  const does = (s: Scan) => [s.previews && 'preview pictures', s.loudness && 'loudness'].filter(Boolean).join(' and ');
  const said = (s: Scan) => `${s.new_only ? 'New files' : 'All files'}${does(s) ? `, ${does(s)}` : ''}`;
  const add = () =>
    work.run('add', async () => {
      const before = new Set(x.scans.map((s) => s.id));
      await tell('POST', '/scans', { previews, loudness });
      id = x.scans.find((s) => !before.has(s.id))?.id ?? '';
    });
  const remove = async () => (await work.run('remove', () => tell('DELETE', `/scans/${id}`))) && history.back();
</script>

{#each x.scans as s (s.id)}
  <button class="go" type="button" onclick={() => (id = s.id)}><Icon name="calendar-clock" /><span class="t"><b>{when(s)}</b><small>{s.on ? said(s) : 'Off'}</small></span><Icon name="chevron-right" /></button>
{/each}
{#if previews || loudness}<button class="btn" type="button" disabled={!!work.busy} onclick={add}><Icon name="plus" />Add a scan</button>
{:else if !x.scans.length}
  <p class="empty">A scan makes preview pictures or measures loudness. Both are off.</p>
  <div class="line"><a class="btn" href="/settings/previews">Preview pictures</a><a class="btn" href="/settings/loudness">Loudness</a></div>
{/if}
{#if work.failed && !scan}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}

{#if scan}
  <Layer title="Scheduled scan" close={() => (id = '')}>
    <Switch label="On" on={scan.on} set={(on) => put({ on })} />
    {#if scan.own}<p class="empty">Runs on its own timetable: {scan.own}. Pick a time to replace it.</p>{/if}
    <div class="hours"><Week days={scan.days ?? []} set={(days) => put({ days })} />
      <span class="span"><span>At</span><input type="time" value={scan.time ?? ''} aria-label="Start" required onchange={(e) => time(e.currentTarget, 'time')} /></span></div>
    {#if previews || scan.previews}<Switch label="Preview pictures" on={scan.previews} set={(previews) => put({ previews })} />{/if}
    {#if loudness || scan.loudness}<Switch label="Loudness" on={scan.loudness} set={(loudness) => put({ loudness })} />{/if}
    <Choice label="Which files" value={scan.new_only} options={[[false, 'All of them'], [true, 'Only new ones']]} set={(new_only) => put({ new_only })} />
    <Make label="Run it now" start={() => api('POST', `/api/schedules/${id}/run`)} />
    <More>
      <Switch label="Stop at a set time" on={!!scan.stop} set={(on) => put({ stop: on ? '07:00' : '' })} />
      {#if scan.stop}<div class="hours"><span class="span"><span>At</span><input type="time" value={scan.stop} aria-label="Stop" required onchange={(e) => time(e.currentTarget, 'stop')} /></span></div>{/if}
      <button class="btn" type="button" disabled={!!work.busy} onclick={remove}><Icon name="trash-2" />Remove this scan</button>
    </More>
    {#if work.failed || refused}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed || refused}</p>{/if}
  </Layer>
{/if}
