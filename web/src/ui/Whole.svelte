<script lang="ts">
  import { untrack } from 'svelte';
  import { clock } from '../lib/format';
  import type { Kind } from '../lib/types';

  /** The stretch an intro or an ending can be in, with the skip in it: for a big move, before the film strip does the exact part. */
  let { start = $bindable(), end = $bindable(), duration, kind, inert = false }: { start: number; end: number; duration: number; kind: Kind; inert?: boolean } = $props();
  let bar: HTMLElement;
  let held = $state<0 | 1 | null>(null);
  const MINUTE = 60_000;
  /** The first ten minutes for an intro, the last ten for an ending; two minutes round a skip that lies further in. */
  const fit = (): [number, number] => (kind === 'intro' ? [0, Math.min(duration, Math.max(10 * MINUTE, end + 2 * MINUTE))] : [Math.max(0, Math.min(duration - 10 * MINUTE, start - 2 * MINUTE)), duration]);
  let shown = $state<[number, number]>([0, 0]);
  $effect.pre(() => {
    void [kind, duration];
    shown = untrack(fit);
  });
  const from = $derived(Math.min(shown[0], start));
  const to = $derived(Math.max(shown[1], end));
  const part = (t: number) => `${((t - from) / (to - from)) * 100}%`;
  const put = (i: 0 | 1, t: number) => (i ? (end = Math.min(duration, Math.max(start + 1000, t))) : (start = Math.max(0, Math.min(end - 1000, t))));
  function at(e: PointerEvent) {
    const box = bar.getBoundingClientRect();
    return from + ((e.clientX - box.left) / box.width) * (to - from);
  }
  function down(e: PointerEvent) {
    if (e.button) return;
    const t = at(e);
    held = Math.abs(t - start) < Math.abs(t - end) ? 0 : 1;
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
  }
  /** Dragged past its edge, the bar shows a little more of the episode with each move. */
  function move(e: PointerEvent) {
    if (held === null) return;
    const t = at(e);
    if (t < from) shown = [Math.max(0, from - MINUTE / 6), to];
    if (t > to) shown = [from, Math.min(duration, to + MINUTE / 6)];
    put(held, Math.max(shown[0], Math.min(shown[1], t)));
  }
  const key = (e: KeyboardEvent, i: 0 | 1) => {
    const n = { ArrowLeft: -5000, ArrowRight: 5000, PageDown: -60000, PageUp: 60000 }[e.key];
    if (!n) return;
    e.preventDefault();
    put(i, (i ? end : start) + n);
  };
</script>

<div class="whole" bind:this={bar} {inert} role="group" aria-label="Where the skip is" onpointerdown={down} onpointermove={move} onpointerup={() => (held = null)} onpointercancel={() => (held = null)}>
  <span class="line {kind}"><i style="left:{part(start)};right:{100 - ((end - from) / (to - from)) * 100}%"></i></span>
  {#each [start, end] as t, i (i)}
    <span class={['grip', kind, { held: held === i }]} style="left:{part(t)}" role="slider" tabindex="0" aria-label={i ? 'Story goes on' : 'Skip starts'} aria-valuemin={0} aria-valuemax={Math.round(duration)} aria-valuenow={Math.round(t)} aria-valuetext={clock(t, true)} onkeydown={(e) => key(e, i ? 1 : 0)}></span>
  {/each}
</div>
