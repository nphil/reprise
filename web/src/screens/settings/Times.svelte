<script lang="ts">
  import { post } from '../../lib/api';
  import type { Hours, Quiet, Settings } from '../../lib/types';
  import { remote, task } from '../../lib/use.svelte';
  import Choice from '../../ui/Choice.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { s, put }: { s: Settings; put: (change: Record<string, unknown>) => Promise<void> } = $props();
  const quiet = remote<Quiet>(() => '/api/quiet-hours');
  const work = task();
  const DAYS = [['mon', 'Monday'], ['tue', 'Tuesday'], ['wed', 'Wednesday'], ['thu', 'Thursday'], ['fri', 'Friday'], ['sat', 'Saturday'], ['sun', 'Sunday']] as const;
  const save = async (next: Quiet) => void (quiet.data = await post<Quiet>('/api/quiet-hours', next));
  const windows = (next: Hours[]) => work.run('hours', () => save({ enabled: quiet.data!.enabled, windows: next }));
  const change = (i: number, to: Partial<Hours>) => windows(quiet.data!.windows.map((w, j) => (j === i ? { ...w, ...to } : w)));
  const toggle = (i: number, day: string) => {
    const { days } = quiet.data!.windows[i]!;
    const next = DAYS.map(([id]) => id as string).filter((d) => (d === day) !== days.includes(d));
    if (next.length) void change(i, { days: next });
  };
</script>

<Choice label="While someone watches" value={s.watching} set={(watching) => put({ watching })} options={[['any', 'Pause'], ['transcodes', 'Pause only if Plex converts the video'], ['never', 'Keep working']]} />
<h3>Quiet hours</h3>
{#if quiet.data}
  {const q = $derived(quiet.data)}
  <Switch label="Rest at set times" on={q.enabled} set={(enabled) => save({ enabled, windows: q.windows.length ? q.windows : [{ start: '22:00', end: '07:00', days: DAYS.map(([id]) => id) }] })} />
  {#if q.enabled}
    {#each q.windows as w, i (i)}
      <div class="hours" aria-busy={!!work.busy}>
        <div class="week" role="group" aria-label="Days">{#each DAYS as [id, name] (id)}<button type="button" aria-pressed={w.days.includes(id)} aria-label={name} onclick={() => toggle(i, id)}>{name.slice(0, 2)}</button>{/each}</div>
        <span class="span"><input type="time" value={w.start} aria-label="From" required onchange={(e) => e.currentTarget.value && change(i, { start: e.currentTarget.value })} /><span>to</span><input type="time" value={w.end} aria-label="Until" required onchange={(e) => e.currentTarget.value && change(i, { end: e.currentTarget.value })} />
          {#if q.windows.length > 1}<button class="icon" type="button" aria-label="Remove these hours" onclick={() => windows(q.windows.filter((_, j) => j !== i))}><Icon name="trash-2" /></button>{/if}</span>
      </div>
    {/each}
    <button class="btn" type="button" disabled={!!work.busy} onclick={() => windows([...q.windows, { start: '09:00', end: '12:00', days: ['sat', 'sun'] }])}><Icon name="plus" />More hours</button>
  {/if}
{/if}
{#if work.failed || quiet.error}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed || quiet.error?.text}</p>{/if}
<h3>Speed</h3>
<Switch label="Use the graphics card" on={s.gpu} set={(gpu) => put({ gpu })} />
