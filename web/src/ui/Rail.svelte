<script lang="ts">
  import { route } from '../lib/router.svelte';
  import Icon from './Icon.svelte';

  const NAV = [['/', 'house', 'Home'], ['/library', 'tv', 'Library'], ['/activity', 'activity', 'Activity'], ['/settings', 'settings', 'Settings']] as const;
  const current = (to: string) => ((to === '/' ? route.path === '/' : route.path.startsWith(to)) ? 'page' : undefined);
</script>

<nav class="rail" aria-label="Main">
  <a class="brand" href="/" data-peer aria-label="Reprise">
    <svg class="mark" viewBox="80 100 320 312" fill="none" stroke-width="26" stroke-linecap="round" aria-hidden="true"><rect x="102" y="122" width="202" height="268" rx="38" stroke="var(--accent)" /><path d="M246 122h72c24 0 44 20 44 44v31M362 251v95c0 24-20 44-44 44h-72" stroke="currentColor" /><rect x="348" y="212" width="28" height="25" rx="7" fill="var(--good)" /></svg>
    <span>Reprise</span>
  </a>
  {#each NAV as [to, icon, label] (to)}<a class="dest" href={to} data-peer aria-current={current(to)}><Icon name={icon} /><span>{label}</span></a>{/each}
</nav>
