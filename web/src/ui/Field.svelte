<script lang="ts">
  import { troubleOf } from '../lib/api';
  import Icon from './Icon.svelte';

  /** One line of text, taken when he leaves it or presses Enter. A secret is never shown, only that there is one. */
  let { label, value, set, type = 'text', placeholder = '', secret = false }: { label: string; value: string; set: (value: string) => Promise<void>; type?: string; placeholder?: string; secret?: boolean } = $props();
  let now = $state<'' | 'busy' | 'taken'>('');
  let failed = $state('');
  async function take(e: Event & { currentTarget: HTMLInputElement }) {
    const input = e.currentTarget;
    const next = input.value.trim();
    if (now === 'busy' || (secret ? !next : next === value)) return;
    failed = '';
    now = 'busy';
    try {
      await set(next);
      if (secret) input.value = '';
      now = 'taken';
      setTimeout(() => now === 'taken' && (now = ''), 2500);
    } catch (error) {
      failed = troubleOf(error).text;
      now = '';
    }
  }
</script>

<div class="set">
  <label class="field"><b>{label}</b>
    <span class="in"><input {type} value={secret ? '' : value} {placeholder} autocomplete={secret ? 'new-password' : 'off'} autocapitalize="none" spellcheck="false" aria-busy={now === 'busy'} onchange={take} onkeydown={(e) => e.key === 'Enter' && e.currentTarget.blur()} />{#if now}<Icon name={now === 'busy' ? 'refresh-cw' : 'check'} class={now} />{/if}</span>
  </label>
  {#if failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{failed}</p>{/if}
</div>
