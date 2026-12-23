<script lang="ts">
  import { clock } from '../lib/format';
  import type { Kind } from '../lib/types';

  /** The whole episode with the skip in it: for a big move, before the film strip does the exact part. */
  let { start = $bindable(), end = $bindable(), duration, kind }: { start: number; end: number; duration: number; kind: Kind } = $props();
  let bar: HTMLElement;
  let held = $state<0 | 1 | null>(null);
  const part = (t: number) => `${(t / duration) * 100}%`;
  const put = (i: 0 | 1, t: number) => (i ? (end = Math.min(duration, Math.max(start + 1000, t))) : (start = Math.max(0, Math.min(end - 1000, t))));
  function to(e: PointerEvent) {
    const box = bar.getBoundingClientRect();
    return ((e.clientX - box.left) / box.width) * duration;
  }
  function down(e: PointerEvent) {
    if (e.button) return;
    const t = to(e);
    held = Math.abs(t - start) < Math.abs(t - end) ? 0 : 1;
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
  }
  const move = (e: PointerEvent) => held !== null && put(held, to(e));
  const key = (e: KeyboardEvent, i: 0 | 1) => {
    const n = { ArrowLeft: -5000, ArrowRight: 5000, PageDown: -60000, PageUp: 60000 }[e.key];
    if (!n) return;
    e.preventDefault();
    put(i, (i ? end : start) + n);
  };
</script>

<div class="whole" bind:this={bar} role="group" aria-label="The whole episode" onpointerdown={down} onpointermove={move} onpointerup={() => (held = null)} onpointercancel={() => (held = null)}>
  <span class="line {kind}"><i style="left:{part(start)};right:{100 - (end / duration) * 100}%"></i></span>
  {#each [start, end] as t, i (i)}
    <span class={['grip', kind, { held: held === i }]} style="left:{part(t)}" role="slider" tabindex="0" aria-label={i ? 'Story goes on' : 'Skip starts'} aria-valuemin={0} aria-valuemax={Math.round(duration)} aria-valuenow={Math.round(t)} aria-valuetext={clock(t, true)} onkeydown={(e) => key(e, i ? 1 : 0)}></span>
  {/each}
</div>
