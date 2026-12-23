<script lang="ts">
  import { troubleOf } from '../lib/api';
  import Icon from './Icon.svelte';

  /** A number with less and more, taken a moment after the last tap. */
  let { label, value, min, max, step = 1, unit = '', set }: { label: string; value: number; min: number; max: number; step?: number; unit?: string; set: (value: number) => Promise<void> } = $props();
  let wish = $state<number | null>(null);
  let failed = $state('');
  let wait: ReturnType<typeof setTimeout>;
  const shown = $derived(wish ?? value);
  function by(n: number) {
    const next = Math.min(max, Math.max(min, shown + n * step));
    wish = next;
    failed = '';
    clearTimeout(wait);
    wait = setTimeout(async () => {
      try {
        await set(next);
      } catch (error) {
        failed = troubleOf(error).text;
      }
      if (wish === next) wish = null;
    }, 500);
  }
</script>

<div class="set">
  <div class="step" role="group" aria-label={label}><b>{label}</b>
    <button class="icon" type="button" aria-label="Less" disabled={shown <= min} onclick={() => by(-1)}><Icon name="minus" /></button>
    <output aria-live="polite">{shown.toLocaleString('en')}{unit}</output>
    <button class="icon" type="button" aria-label="More" disabled={shown >= max} onclick={() => by(1)}><Icon name="plus" /></button>
  </div>
  {#if failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{failed}</p>{/if}
</div>
