<script lang="ts">
  import { pictureAt } from '../lib/pictures';
  import type { Sheet } from '../lib/types';

  /** The picture at one moment: at once from the small ones, then the sharp one when it rests. */
  let { id, at, sheets, label, dim = false }: { id: string; at: number; sheets: Sheet[]; label: string; dim?: boolean } = $props();
  const rough = $derived(pictureAt(sheets, at));
  let sharp = $state({ at: -1, src: '' });
  $effect(() => {
    const t = Math.max(0, Math.round(at));
    const wait = setTimeout(() => {
      const img = new Image();
      img.onload = () => t === Math.max(0, Math.round(at)) && (sharp = { at: t, src: img.src });
      img.src = `/api/reprise/media/${id}/frame?t_ms=${t}&w=640`;
    }, 260);
    return () => clearTimeout(wait);
  });
</script>

<figure class={["shot", { dim }]}>
  <div class="frame" role="img" aria-label={label}>
    {#if rough}<i style="{rough.style};width:{Math.min(100, (rough.ratio / (16 / 9)) * 100)}%"></i>{/if}
    {#if sharp.src && sharp.at === Math.max(0, Math.round(at))}<img src={sharp.src} alt="" />{/if}
  </div>
  <figcaption>{label}</figcaption>
</figure>
