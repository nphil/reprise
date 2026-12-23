<script lang="ts">
  import { post } from '../lib/api';
  import { task } from '../lib/use.svelte';
  import Connect from '../ui/Connect.svelte';
  import Icon from '../ui/Icon.svelte';
  import Mark from '../ui/Mark.svelte';

  /** The first run: Plex, its libraries, done. */
  let missing = $state<string[] | null>(null);
  const work = task();
  const enter = () => location.assign('/');
  const later = async () => (await work.run('later', () => post('/api/setup/skip'))) && enter();
</script>

<div class="door">
  <Mark />
  {#if missing}
    <h1>Almost there</h1>
    {#each missing as line (line)}<p class="bad"><Icon name="folder" />{line}</p>{/each}
    <a class="btn primary" href="/settings/plex?part=folders" onclick={(e) => (e.preventDefault(), location.assign('/settings/plex?part=folders'))}>Set the folders</a>
    <button class="btn" type="button" onclick={enter}>Later</button>
  {:else}
    <h1>Connect Plex</h1>
    <Connect done={(list) => (list.length ? (missing = list) : enter())} />
    <button class="btn quiet" type="button" disabled={!!work.busy} onclick={later}>Later</button>
    {#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
  {/if}
</div>
