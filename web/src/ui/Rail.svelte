<script lang="ts">
  import { route } from '../lib/router.svelte';
  import Icon from './Icon.svelte';
  import Mark from './Mark.svelte';

  const NAV = [['/', 'house', 'Home'], ['/library', 'tv', 'Library'], ['/activity', 'activity', 'Activity'], ['/settings', 'settings', 'Settings']] as const;
  const current = (to: string) => ((to === '/' ? route.path === '/' : route.path.startsWith(to)) ? 'page' : undefined);
</script>

<nav class="rail" aria-label="Main">
  <a class="brand" href="/" data-peer aria-label="Reprise">
    <Mark />
    <span>Reprise</span>
  </a>
  {#each NAV as [to, icon, label] (to)}<a class="dest" href={to} data-peer aria-current={current(to)}><Icon name={icon} /><span>{label}</span></a>{/each}
</nav>
