<script lang="ts">
  import type { Settings } from '../../lib/types';
  import Choice from '../../ui/Choice.svelte';
  import Switch from '../../ui/Switch.svelte';
  let { s, put }: { s: Settings; put: (change: Record<string, unknown>) => Promise<void> } = $props();
</script>

<Choice label="Send to Plex" value={s.send} set={(send) => put({ send })} options={[['auto', 'Sure ones by itself'], ['ask', 'When I say so'], ['never', 'Never']]} />
<h3>What it looks at</h3>
<Switch label="Do the whole library" on={s.whole} set={(whole) => put({ whole })} />
