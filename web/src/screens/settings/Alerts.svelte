<script lang="ts">
  import { Failed, post } from '../../lib/api';
  import type { Settings } from '../../lib/types';
  import { task } from '../../lib/use.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { s, put }: { s: Settings; put: (change: Record<string, unknown>) => Promise<void> } = $props();
  const work = task();
  let sent = $state(false);
  async function test() {
    sent = false;
    sent = await work.run('test', async () => {
      const said = await post<{ sent: boolean; message: string }>('/api/reprise/alerts/test');
      if (!said.sent) throw new Failed({ text: said.message, status: 0 });
    });
  }
  const phone = (change: Partial<Settings['phone']>) => work.run('phone', () => put({ phone: change }));
</script>

<Switch label="When something is wrong" on={s.alerts} set={(alerts) => put({ alerts })} />
<Switch label="When there is a question for you" on={s.phone.enabled} set={(enabled) => put({ phone: { enabled } })} />
{#if s.phone.enabled}
  <div class="hours"><b>No questions from</b><span class="span"><input type="time" value={s.phone.quiet_from} aria-label="No questions from" onchange={(e) => e.currentTarget.value && phone({ quiet_from: e.currentTarget.value })} /><span>to</span><input type="time" value={s.phone.quiet_until} aria-label="No questions until" onchange={(e) => e.currentTarget.value && phone({ quiet_until: e.currentTarget.value })} /></span></div>
{/if}
<div class="line"><button class="btn" type="button" onclick={test} disabled={!!work.busy}>Send a test</button><span role="status">{work.busy === 'test' ? 'Sending' : sent ? 'Sent' : ''}</span></div>
{#if work.failed}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed}</p>{/if}
