<script lang="ts">
  import { wished } from '../lib/use.svelte';
  import Icon from './Icon.svelte';

  /** One line of text, taken when he leaves it or presses Enter. A secret is never shown, only that there is one. */
  let { label, value, set, type = 'text', placeholder = '', secret = false }: { label: string; value: string; set: (value: string) => Promise<void>; type?: string; placeholder?: string; secret?: boolean } = $props();
  const now = wished(() => value, (to: string) => set(to));
  let taken = $state(false);
  async function take(e: Event & { currentTarget: HTMLInputElement }) {
    const input = e.currentTarget;
    const next = input.value.trim();
    if (secret ? !next : next === now.value) return;
    taken = false;
    await now.set(next);
    if (now.busy || now.failed) return;
    if (secret) input.value = '';
    taken = true;
    setTimeout(() => (taken = false), 2500);
  }
</script>

<div class="set">
  <label class="field"><b>{label}</b>
    <span class="in"><input {type} value={secret ? '' : now.value} {placeholder} autocomplete={secret ? 'new-password' : 'off'} autocapitalize="none" spellcheck="false" aria-busy={now.busy} onchange={take} onkeydown={(e) => e.key === 'Enter' && e.currentTarget.blur()} />{#if now.busy}<Icon name="refresh-cw" class="busy" />{:else if taken}<Icon name="check" class="taken" />{/if}</span>
  </label>
  {#if now.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{now.failed}</p>{/if}
</div>
