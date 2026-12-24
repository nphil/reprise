<script lang="ts">
  import { pictureAt } from '../lib/pictures';
  import type { Edge } from '../lib/types';

  /** The picture at one moment: at once from the small ones, then the sharp one when it rests. `blank`: the small ones did not come. */
  let { id, at, sheets, blank, label, dim = false }: { id: string; at: number; sheets: Edge[]; blank: boolean; label: string; dim?: boolean } = $props();
  const rough = $derived(pictureAt(sheets, at));
  let sharp = $state({ at: -1, src: '' });
  const clear = $derived(!!sharp.src && sharp.at === Math.max(0, Math.round(at)));
  let wide = $state(0);
  $effect(() => {
    const t = Math.max(0, Math.round(at));
    if (!wide) return;
    const w = wide * devicePixelRatio > 700 ? 960 : 640;
    const wait = setTimeout(() => {
      const img = new Image();
      img.onload = () => t === Math.max(0, Math.round(at)) && (sharp = { at: t, src: img.src });
      img.src = `/api/reprise/media/${id}/frame?t_ms=${t}&w=${w}`;
    }, 260);
    return () => clearTimeout(wait);
  });
</script>

<figure class={['shot', { dim }]}>
  <div class={['frame', { wait: !rough && !clear && !blank }]} role="img" aria-label={label} bind:clientWidth={wide}>
    {#if rough}<i style="{rough.style};{rough.ratio >= 16 / 9 ? 'width:100%' : 'height:100%'}"></i>{/if}
    {#if clear}<img src={sharp.src} alt="" />{:else if blank && !rough}<small>No picture</small>{/if}
  </div>
  <figcaption>{label}</figcaption>
</figure>
