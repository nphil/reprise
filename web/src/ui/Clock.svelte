<script lang="ts">
  import Icon from './Icon.svelte';

  /** The hours set here are read on the server's clock. Said only where that is not the clock of who sets them. */
  let { offset }: { offset: number } = $props();
  const now = new Date();
  const ahead = $derived(offset + now.getTimezoneOffset());
  const time = (minutes: number) => new Date(now.getTime() + minutes * 60000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
</script>

{#if ahead}<p class="bad"><Icon name="triangle-alert" />Reprise's clock says {time(ahead)}, yours says {time(0)}. These hours follow Reprise's. Its time zone is the TZ it was installed with.</p>{/if}
