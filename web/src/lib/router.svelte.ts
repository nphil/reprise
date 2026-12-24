import { tick } from 'svelte';

export const route = $state({ path: location.pathname, search: location.search });
/** How many pages of ours lie under this one, so Back never leaves the app by surprise. */
const depth = () => (history.state as { depth?: number } | null)?.depth ?? 0;
/** The depth of the entry on screen, to know how far the browser has moved. */
let here = depth();

/** A screen with something he would lose: `holds` says whether it does, `ask` asks him and runs `go` when he may leave. */
interface Guard {
  holds: () => boolean;
  ask: (go: () => void) => void;
}
let guard: Guard | null = null;
/** Set while the browser is being put back where he was, so that move is not taken for one of his. */
let returned: (() => void) | null = null;

/** Guards the screen until the returned function is called. */
export function guardLeaving(holds: Guard['holds'], ask: Guard['ask']): () => void {
  const mine = (guard = { holds, ask });
  return () => {
    if (guard === mine) guard = null;
  };
}

function read() {
  route.path = location.pathname;
  route.search = location.search;
  here = depth();
}

export function go(to: string, replace = false) {
  const moved = new URL(to, location.href).pathname !== location.pathname;
  const move = () => {
    if (!replace) history.replaceState({ ...history.state, y: scrollY }, '');
    history[replace ? 'replaceState' : 'pushState']({ depth: depth() + (replace ? 0 : 1) }, '', to);
    read();
    if (moved) scrollTo(0, 0);
  };
  if (moved && guard?.holds()) guard.ask(move);
  else move();
}
/** Close this layer: back to where he came from, or to `home` when the address was opened directly. */
export function back(home: string) {
  if (depth()) history.back();
  else go(home, true);
}
/** An entry of its own for something laid over the page, so that Back closes it. */
export function over() {
  history.pushState({ ...history.state, depth: depth() + 1 }, '');
  here = depth();
}
/** A page opened by its address has nothing of ours under it: Home is put there, so that Back can be asked about. */
export function underpin() {
  if (depth()) return;
  const url = location.href;
  history.replaceState({ depth: 0 }, '', '/');
  history.pushState({ depth: 1 }, '', url);
  here = 1;
}

history.scrollRestoration = 'manual';
addEventListener('popstate', async () => {
  if (returned) {
    const then = returned;
    returned = null;
    return then();
  }
  const steps = here - depth();
  if (steps && location.pathname !== route.path && guard?.holds()) {
    // He went back from something not saved: the page is put back first, then he is asked.
    const { ask } = guard;
    returned = () => ask(() => history.go(-steps));
    history.go(steps);
    return;
  }
  read();
  await tick();
  scrollTo(0, (history.state as { y?: number } | null)?.y ?? 0);
});
addEventListener('click', (e) => {
  if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const link = (e.target as Element).closest('a[href^="/"]');
  if (!link || link.hasAttribute('target')) return;
  e.preventDefault();
  // The places in the rail are neighbours, not steps: Back does not walk through them.
  go(link.getAttribute('href')!, link.hasAttribute('data-peer'));
});
