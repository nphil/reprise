<script lang="ts">
  import { clock } from '../lib/format';
  import { pictureAt, stepFrom } from '../lib/pictures';
  import type { Edge } from '../lib/types';
  import Icon from './Icon.svelte';

  /** The film under a fixed line: pull it, or step by picture or by change of scene. */
  let { at = $bindable(), min, max, sheets, blank, name, side }: { at: number; min: number; max: number; sheets: Edge[]; blank: boolean; name: string; side: 'start' | 'end' } = $props();
  const TILE = 1500; // ms per picture
  let wide = $state(360);
  let high = $state(56);
  const PX = $derived(high / 1080); // per ms: a picture stands about as wide as it is, whatever the height
  const cuts = $derived(sheets.flatMap((s) => s.cuts));
  let held = $state(false);
  let from = { x: 0, at: 0 };

  const origin = $derived(Math.round(at / 12000) * 12000);
  const reach = $derived(Math.ceil((wide / PX / 2 + 12000) / TILE));
  const seen = $derived(cuts.filter((c) => Math.abs(c - origin) < reach * TILE));
  // A picture never runs across a change of scene, so what stands left and right of the line is what is really there.
  const marks = $derived(
    [...Array.from({ length: reach * 2 + 1 }, (_, i) => origin + (i - reach) * TILE).filter((t) => t >= 0 && t <= max + TILE && !seen.some((c) => Math.abs(c - t) < TILE / 5)), ...seen].sort((x, y) => x - y),
  );
  const clamp = (t: number) => Math.min(max, Math.max(min, t));

  function down(e: PointerEvent) {
    if (e.button) return;
    (e.currentTarget as Element).setPointerCapture(e.pointerId);
    held = true;
    from = { x: e.clientX, at };
  }
  const move = (e: PointerEvent) => held && (at = clamp(from.at - (e.clientX - from.x) / PX));
  function up() {
    if (!held) return;
    held = false;
    // A skip nearly always begins and ends where the scene changes: let go close to one and it takes it.
    const near = cuts.reduce((best, c) => (Math.abs(c - at) < Math.abs(best - at) ? c : best), Infinity);
    if (at !== from.at && Math.abs(near - at) < 160) at = clamp(near);
  }
  const step = (n: 1 | -1) => (at = clamp(stepFrom(sheets[0] ?? null, at, n)));
  const before = $derived(cuts.findLast((c) => c < at - 20));
  const after = $derived(cuts.find((c) => c > at + 20));
  const cut = (c: number | undefined) => c !== undefined && (at = clamp(c));
  function key(e: KeyboardEvent) {
    const n = ({ ArrowLeft: -1, ArrowRight: 1 } as const)[e.key as 'ArrowLeft'];
    if (!n) return;
    e.preventDefault();
    if (e.shiftKey) cut(n < 0 ? before : after);
    else step(n);
  }
</script>

<div class={["film", { held, wait: !sheets.length && !blank }]} bind:clientWidth={wide} bind:clientHeight={high} role="slider" tabindex="0" aria-label={name} aria-valuemin={Math.round(min)} aria-valuemax={Math.round(max)} aria-valuenow={Math.round(at)} aria-valuetext={clock(at, true)} onpointerdown={down} onpointermove={move} onpointerup={up} onpointercancel={up} onkeydown={key}>
  <div class="reel" style:transform="translate3d({wide / 2 - (at - origin) * PX}px,0,0)">
    {#each marks.slice(0, -1) as t, i (t)}
      {const till = $derived(marks[i + 1]!)}
      {const p = $derived(pictureAt(sheets, (t + till) / 2))}
      <i style="left:{(t - origin) * PX}px;width:{(till - t) * PX}px">{#if p}<u style={p.style}></u>{/if}</i>
    {/each}
    {#each seen as c (c)}<b style="left:{(c - origin) * PX}px"></b>{/each}
  </div>
  <span class="gone {side}"></span><span class="line"></span>
</div>
<div class="nudge">
  <button type="button" class="icon" aria-label="{name}: scene change before" disabled={before === undefined} onclick={() => cut(before)}><Icon name="chevrons-left" /></button>
  <button type="button" class="icon" aria-label="{name}: one picture back" onclick={() => step(-1)}><Icon name="chevron-left" /></button>
  <output>{clock(at, true)}</output>
  <button type="button" class="icon" aria-label="{name}: one picture on" onclick={() => step(1)}><Icon name="chevron-right" /></button>
  <button type="button" class="icon" aria-label="{name}: next scene change" disabled={after === undefined} onclick={() => cut(after)}><Icon name="chevrons-right" /></button>
</div>
