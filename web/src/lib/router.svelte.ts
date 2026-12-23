import { tick } from 'svelte';

export const route = $state({ path: location.pathname, search: location.search });
/** How many pages of ours lie under this one, so Back never leaves the app by surprise. */
const depth = () => (history.state as { depth?: number } | null)?.depth ?? 0;

function read() {
  route.path = location.pathname;
  route.search = location.search;
}

export function go(to: string, replace = false) {
  if (!replace) history.replaceState({ ...history.state, y: scrollY }, '');
  const moved = new URL(to, location.href).pathname !== location.pathname;
  history[replace ? 'replaceState' : 'pushState']({ depth: depth() + (replace ? 0 : 1) }, '', to);
  read();
  if (moved) scrollTo(0, 0);
}
/** Close this layer: back to where he came from, or to `home` when the address was opened directly. */
export function back(home: string) {
  if (depth()) history.back();
  else go(home, true);
}

history.scrollRestoration = 'manual';
addEventListener('popstate', async () => {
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
