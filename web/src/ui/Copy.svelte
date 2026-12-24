<script lang="ts">
  import Icon from './Icon.svelte';

  /** A line for another app, with a button that copies it. */
  let { label, text }: { label: string; text: string } = $props();
  let copied = $state(false);
  let field: HTMLInputElement;
  async function copy() {
    field.select();
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      document.execCommand('copy'); // a page without https has no clipboard
    }
    copied = true;
    setTimeout(() => (copied = false), 2000);
  }
</script>

<div class="field"><b>{label}</b>
  <span class="in"><input bind:this={field} readonly value={text} aria-label={label} /><button class="btn" type="button" onclick={copy}><Icon name={copied ? 'check' : 'copy-plus'} />{copied ? 'Copied' : 'Copy'}</button></span>
</div>
