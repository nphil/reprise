<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import Icon from './Icon.svelte';

  /** A sheet over the page. A tap beside it, Escape and Back close it. */
  let { title, close, children }: { title: string; close: () => void; children: Snippet } = $props();
  let box: HTMLDialogElement;
  const leave = () => history.back();
  onMount(() => {
    history.pushState({ ...history.state, depth: (history.state?.depth ?? 0) + 1 }, '');
    addEventListener('popstate', close, { once: true });
    box.showModal();
    return () => removeEventListener('popstate', close);
  });
</script>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
<dialog class="layer" bind:this={box} aria-label={title} oncancel={(e) => (e.preventDefault(), leave())} onclick={(e) => e.target === box && leave()}>
  <div class="in">
    <header><h2>{title}</h2><button class="icon" type="button" aria-label="Close" onclick={leave}><Icon name="x" /></button></header>
    {@render children()}
  </div>
</dialog>
