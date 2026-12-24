<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import Icon from './Icon.svelte';

  /** A short clip made when it is asked for. It is fetched whole first: an iPhone plays no video from an address that can't answer in parts. */
  let { src, children }: { src: string; children: Snippet } = $props();
  let url = $state('');
  let failed = $state('');
  let video = $state<HTMLVideoElement>();
  onMount(() => {
    const gone = new AbortController();
    fetch(src, { signal: gone.signal })
      .then(async (r) => {
        if (r.ok) url = URL.createObjectURL(await r.blob());
        else failed = (await r.json().catch(() => null))?.error ?? 'This could not be played.';
      })
      .catch(() => gone.signal.aborted || (failed = 'Reprise does not answer.'));
    return () => (gone.abort(), URL.revokeObjectURL(url));
  });
  /** With sound where the browser allows it, else silent: the picture must move either way. */
  const play = () =>
    video?.play().catch(() => {
      if (!video) return;
      video.muted = true;
      video.play().catch(() => {});
    });
</script>

<!-- svelte-ignore a11y_media_has_caption -->
<video class="clip" bind:this={video} controls playsinline src={url || undefined} onloadeddata={play} onerror={() => url && (failed = 'This could not be played.')}></video>
<p role="status">{#if failed}<Icon name="triangle-alert" class="warn" />{failed}{:else if url}<Icon name="check" />{@render children()}{:else}<Icon name="refresh-cw" class="busy" />Making the clip{/if}</p>
