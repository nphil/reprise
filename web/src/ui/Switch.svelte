<script lang="ts">
  import { wished } from '../lib/use.svelte';
  import Icon from './Icon.svelte';

  /** On or off, taken at once. It shows the new state, says when it was refused and why, and goes back. */
  let { label, on, set, disabled = false }: { label: string; on: boolean; set: (on: boolean) => Promise<void>; disabled?: boolean } = $props();
  const now = wished(() => on, (to: boolean) => set(to));
</script>

<div class="set">
  <button type="button" role="switch" aria-checked={now.value} aria-busy={now.busy} {disabled} onclick={() => now.set(!now.value)}><span>{label}</span><i class="knob"></i></button>
  {#if now.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{now.failed}</p>{/if}
</div>
