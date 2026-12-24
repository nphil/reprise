<script lang="ts" generics="T extends string | number | boolean">
  import { wished } from '../lib/use.svelte';
  import Icon from './Icon.svelte';

  /** One of a few, taken at once. */
  let { label, value, options, set }: { label: string; value: T; options: [T, string][]; set: (value: T) => Promise<void> } = $props();
  const now = wished(() => value, (to: T) => set(to));
</script>

<div class="set">
  <h3>{label}</h3>
  <div class="opts" role="radiogroup" aria-label={label} aria-busy={now.busy}>
    {#each options as [id, text] (id)}<button type="button" role="radio" aria-checked={now.value === id} onclick={() => id !== now.value && now.set(id)}><i class="rad"></i><span>{text}</span></button>{/each}
  </div>
  {#if now.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{now.failed}</p>{/if}
</div>
