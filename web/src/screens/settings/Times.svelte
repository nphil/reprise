<script lang="ts">
  import { post } from '../../lib/api';
  import { DAYS } from '../../lib/format';
  import type { Hours, Put, Quiet, Settings } from '../../lib/types';
  import { inTurn, remote, wished } from '../../lib/use.svelte';
  import Choice from '../../ui/Choice.svelte';
  import Clock from '../../ui/Clock.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Switch from '../../ui/Switch.svelte';
  import Week from '../../ui/Week.svelte';

  let { s, put }: { s: Settings; put: Put } = $props();
  const quiet = remote<Quiet>(() => '/api/quiet-hours');
  /** The hours go as one whole, so each change is made on top of the one before it, sent or not. */
  const hours = wished(
    () => quiet.data,
    (next: Quiet | null) => inTurn(async () => void (quiet.data = await post<Quiet>('/api/quiet-hours', next))),
  );
  const set = (to: Partial<Quiet>) => hours.set({ ...hours.value!, ...to });
  const change = (i: number, to: Partial<Hours>) => set({ windows: hours.value!.windows.map((w, j) => (j === i ? { ...w, ...to } : w)) });
  /** A time typed in the box; a refused one goes back to what is saved. */
  async function time(input: HTMLInputElement, i: number, end: 'start' | 'end') {
    if (!input.value) return;
    await change(i, { [end]: input.value });
    if (hours.failed) input.value = hours.value!.windows[i]![end];
  }
</script>

<Choice label="While someone watches" value={s.watching} set={(watching) => put({ watching })} options={[['any', 'Pause'], ['transcodes', 'Pause only if Plex converts the video'], ['never', 'Keep working']]} />
<h3>Quiet hours</h3>
{#if hours.value}
  {const q = $derived(hours.value)}
  <Switch label="Rest at set times" on={q.enabled} set={(enabled) => set({ enabled, windows: q.windows.length ? q.windows : [{ start: '22:00', end: '07:00', days: DAYS.map(([id]) => id) }] })} />
  {#if q.enabled}
    {#each q.windows as w, i (i)}
      <div class="hours" aria-busy={hours.busy}>
        <Week days={w.days} set={(days) => change(i, { days })} />
        <span class="span"><input type="time" value={w.start} aria-label="From" required onchange={(e) => time(e.currentTarget, i, 'start')} /><span>to</span><input type="time" value={w.end} aria-label="Until" required onchange={(e) => time(e.currentTarget, i, 'end')} />
          {#if q.windows.length > 1}<button class="icon" type="button" aria-label="Remove these hours" onclick={() => set({ windows: q.windows.filter((_, j) => j !== i) })}><Icon name="trash-2" /></button>{/if}</span>
      </div>
    {/each}
    <button class="btn" type="button" onclick={() => set({ windows: [...q.windows, { start: '09:00', end: '12:00', days: ['sat', 'sun'] }] })}><Icon name="plus" />More hours</button>
    <Clock offset={s.utc_offset} />
  {/if}
{/if}
{#if hours.failed || quiet.error}<p class="bad" role="alert"><Icon name="triangle-alert" />{hours.failed || quiet.error?.text}</p>{/if}
<h3>Speed</h3>
<Switch label="Use the graphics card" on={s.gpu} set={(gpu) => put({ gpu })} />
