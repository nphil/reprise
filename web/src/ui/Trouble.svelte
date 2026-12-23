<script lang="ts">
  import type { Trouble } from '../lib/types';
  import Icon from './Icon.svelte';
  let { trouble, retry }: { trouble: Trouble; retry: () => void } = $props();
</script>

<section class="needs" role="alert"><Icon name="triangle-alert" /><b>{trouble.text}</b><button class="btn" type="button" onclick={retry}>Try again</button></section>
