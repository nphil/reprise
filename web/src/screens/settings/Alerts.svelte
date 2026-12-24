<script lang="ts">
  import { Failed, post, troubleOf } from '../../lib/api';
  import type { Put, Settings } from '../../lib/types';
  import { task } from '../../lib/use.svelte';
  import Clock from '../../ui/Clock.svelte';
  import Icon from '../../ui/Icon.svelte';
  import Switch from '../../ui/Switch.svelte';

  let { s, put }: { s: Settings; put: Put } = $props();
  const work = task();
  let sent = $state(false);
  async function test() {
    sent = false;
    sent = await work.run('test', async () => {
      const said = await post<{ sent: boolean; message: string }>('/api/reprise/alerts/test');
      if (!said.sent) throw new Failed({ text: said.message, status: 0 });
    });
  }
  let refused = $state('');
  /** A time typed in the box; a refused one goes back to what is saved. */
  async function time(input: HTMLInputElement, key: 'quiet_from' | 'quiet_until') {
    if (!input.value) return;
    refused = '';
    try {
      await put({ phone: { [key]: input.value } });
    } catch (error) {
      refused = troubleOf(error).text;
      input.value = s.phone[key];
    }
  }
</script>

<Switch label="When something is wrong" on={s.alerts} set={(alerts) => put({ alerts })} />
<Switch label="When there is a question for you" on={s.phone.enabled} set={(enabled) => put({ phone: { enabled } })} />
{#if s.phone.enabled}
  <div class="hours"><b>No questions from</b><span class="span"><input type="time" value={s.phone.quiet_from} aria-label="No questions from" onchange={(e) => time(e.currentTarget, 'quiet_from')} /><span>to</span><input type="time" value={s.phone.quiet_until} aria-label="No questions until" onchange={(e) => time(e.currentTarget, 'quiet_until')} /></span></div>
  <Clock offset={s.utc_offset} />
{/if}
<div class="line"><button class="btn" type="button" onclick={test} disabled={!!work.busy}>Send a test</button><span role="status">{work.busy === 'test' ? 'Sending' : sent ? 'Sent' : ''}</span></div>
{#if work.failed || refused}<p class="bad" role="alert"><Icon name="triangle-alert" />{work.failed || refused}</p>{/if}
