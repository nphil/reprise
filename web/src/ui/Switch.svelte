<script lang="ts">
  import { troubleOf } from '../lib/api';
  import Icon from './Icon.svelte';

  /** On or off, taken at once. It shows the new state, says when it was refused and why, and goes back. */
  let { label, on, set, disabled = false }: { label: string; on: boolean; set: (on: boolean) => Promise<void>; disabled?: boolean } = $props();
  let wish = $state<boolean | null>(null);
  let failed = $state('');
  async function flip() {
    if (wish !== null) return;
    failed = '';
    wish = !on;
    try {
      await set(wish);
    } catch (error) {
      failed = troubleOf(error).text;
    }
    wish = null;
  }
</script>

<div class="set">
  <button type="button" role="switch" aria-checked={wish ?? on} aria-busy={wish !== null} {disabled} onclick={flip}><span>{label}</span><i class="knob"></i></button>
  {#if failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{failed}</p>{/if}
</div>
