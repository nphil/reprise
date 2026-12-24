<script lang="ts">
  import { onDestroy } from 'svelte';
  import { troubleOf } from '../lib/api';
  import Icon from './Icon.svelte';

  /** A number with less and more, taken a moment after the last tap. */
  let { label, value, min, max, step = 1, unit = '', set }: { label: string; value: number; min: number; max: number; step?: number; unit?: string; set: (value: number) => Promise<void> } = $props();
  let wish = $state<number | null>(null);
  let failed = $state('');
  let wait: number | undefined;
  /** The change not sent yet. */
  let due: (() => Promise<void>) | null = null;
  const shown = $derived(wish ?? value);
  function by(n: number) {
    const next = Math.min(max, Math.max(min, shown + n * step));
    const send = set; // what this number belongs to is fixed by the tap, not by what is open when it is sent
    wish = next;
    failed = '';
    clearTimeout(wait);
    due = async () => {
      due = null;
      try {
        await send(next);
      } catch (error) {
        failed = troubleOf(error).text;
      }
      if (wish === next) wish = null;
    };
    wait = window.setTimeout(due, 500);
  }
  // Closing the sheet sends what he tapped.
  onDestroy(() => {
    clearTimeout(wait);
    void due?.();
  });
</script>

<div class="set">
  <div class="step" role="group" aria-label={label}><b>{label}</b>
    <button class="icon" type="button" aria-label="Less" disabled={shown <= min} onclick={() => by(-1)}><Icon name="minus" /></button>
    <output aria-live="polite">{shown.toLocaleString('en')}{unit}</output>
    <button class="icon" type="button" aria-label="More" disabled={shown >= max} onclick={() => by(1)}><Icon name="plus" /></button>
  </div>
  {#if failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{failed}</p>{/if}
</div>
