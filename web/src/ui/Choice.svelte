<script lang="ts" generics="T extends string | number | boolean">
  import { troubleOf } from '../lib/api';
  import Icon from './Icon.svelte';

  /** One of a few, taken at once. */
  let { label, value, options, set }: { label: string; value: T; options: [T, string][]; set: (value: T) => Promise<void> } = $props();
  let wish = $state<T | null>(null);
  let failed = $state('');
  async function pick(to: T) {
    if (wish !== null || to === value) return;
    failed = '';
    wish = to;
    try {
      await set(to);
    } catch (error) {
      failed = troubleOf(error).text;
    }
    wish = null;
  }
</script>

<div class="set">
  <h3>{label}</h3>
  <div class="opts" role="radiogroup" aria-label={label} aria-busy={wish !== null}>
    {#each options as [id, text] (id)}<button type="button" role="radio" aria-checked={(wish ?? value) === id} onclick={() => pick(id)}><i class="rad"></i><span>{text}</span></button>{/each}
  </div>
  {#if failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{failed}</p>{/if}
</div>
