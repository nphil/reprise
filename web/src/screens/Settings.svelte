<script lang="ts">
  import { patch, post, troubleOf } from '../lib/api';
  import { back } from '../lib/router.svelte';
  import { setTheme, theme, THEMES } from '../lib/theme.svelte';
  import { remote } from '../lib/use.svelte';
  import type { Hours, Settings } from '../lib/types';
  import Choice from '../ui/Choice.svelte';
  import Icon from '../ui/Icon.svelte';
  import Switch from '../ui/Switch.svelte';
  import TroubleBox from '../ui/Trouble.svelte';

  let { group }: { group: string } = $props();
  let again = $state(0);
  let tested = $state('');
  const page = remote<Settings>(() => '/api/app/settings', () => again);
  const s = $derived(page.data);
  /** Every change goes at once; what the server keeps comes back and is what the page shows. */
  const put = async (change: Partial<Settings>) => void (page.data = await patch<Settings>('/api/app/settings', change));
  const flag = (key: keyof Settings) => (on: boolean) => put({ [key]: on });
  const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const days = (h: Hours) => (h.days.length === 7 ? 'Every day' : h.days.length > 2 ? `${DAYS[h.days[0]!]} to ${DAYS[h.days.at(-1)!]}` : h.days.map((d) => DAYS[d]).join(' and '));
  const SEND = { never: 'Never sends to Plex', asked: 'Sends when you say so', sure: 'Sends sure ones by itself' };
  const WATCH = { off: 'Works while someone watches', converting: 'Pauses while Plex converts', always: 'Pauses while someone watches' };
  const groups = $derived(
    s && [
      { id: 'skips', icon: 'skip-forward', name: 'Skips', now: SEND[s.send] },
      { id: 'plex', icon: 'server', name: 'Plex and sources', now: s.plex.text },
      { id: 'when', icon: 'clock', name: 'When it works', now: WATCH[s.watching] },
      { id: 'alerts', icon: 'bell', name: 'Alerts', now: s.phone ? `Phone, not ${s.phone_from} to ${s.phone_to}` : 'Off' },
      { id: 'app', icon: 'palette', name: 'This app', now: theme.choice === 'auto' ? 'Follows your device' : (THEMES.find((t) => t.id === theme.choice)?.name ?? '') },
      { id: 'expert', icon: 'wrench', name: 'Expert', now: '' },
    ],
  );
  const open = $derived(group || 'skips');
  const quiet = (i: number, change: Partial<Hours>) => put({ quiet: s!.quiet.map((h, j) => (j === i ? { ...h, ...change } : h)) });
  async function test() {
    tested = 'Sending';
    try {
      await post('/api/reprise/alerts/test');
      tested = 'Sent';
    } catch (error) {
      tested = troubleOf(error).text;
    }
  }
</script>

{#if page.error && !s}<TroubleBox trouble={page.error} retry={() => again++} />
{:else if s && groups}
  <div class={['settings', { inside: !!group }]}>
    <nav aria-label="Settings">
      <h1>Settings</h1>
      {#each groups as g (g.id)}
        <a href="/settings/{g.id}" class={{ expert: g.id === 'expert' }} aria-current={open === g.id ? 'page' : undefined}><Icon name={g.icon} /><span class="t"><b>{g.name}</b>{#if g.now}<small>{g.now}</small>{/if}</span><Icon name="chevron-right" /></a>
      {/each}
    </nav>
    <section class="panel">
      <button class="crumb" type="button" onclick={() => back('/settings')}><Icon name="chevron-left" />Settings</button>
      <h2>{groups.find((g) => g.id === open)?.name}</h2>
      {#if open === 'skips'}
        <Choice label="Send to Plex" value={s.send} set={(send) => put({ send })} options={[['sure', 'Sure ones by itself'], ['asked', 'When I say so'], ['never', 'Never']]} />
        <Switch label="Do the whole library" on={s.library} set={flag('library')} />
      {:else if open === 'plex'}
        <div class="fact"><Icon name={s.plex.ok ? 'circle-check' : 'triangle-alert'} /><span class="t"><b>{s.plex.name}</b><small>{s.plex.text}</small></span></div>
        <h3>Libraries</h3>
        {#each s.libraries as l (l.id)}<Switch label={l.name} on={l.on} set={(on) => put({ libraries: s.libraries.map((x) => (x.id === l.id ? { ...x, on } : x)) })} />{/each}
        <h3>Sources</h3>
        <Switch label="Look up times online" on={s.online} set={flag('online')} />
        <Switch label="Check with the picture model" on={s.picture_check} set={flag('picture_check')} />
        <div class="fact"><Icon name="download" /><span class="t"><b>Sonarr and Radarr</b><small>{s.sonarr}</small></span></div>
      {:else if open === 'when'}
        <Choice label="While someone watches" value={s.watching} set={(watching) => put({ watching })} options={[['always', 'Pause'], ['converting', 'Pause only if Plex converts the video'], ['off', 'Keep working']]} />
        <h3>Quiet hours</h3>
        <Switch label="Rest at set times" on={s.quiet_on} set={flag('quiet_on')} />
        {#if s.quiet_on}
          {#each s.quiet as h, i (i)}
            <div class="hours"><b>{days(h)}</b><span class="span"><input type="time" value={h.from} aria-label="{days(h)}, from" onchange={(e) => quiet(i, { from: e.currentTarget.value })} /><span>to</span><input type="time" value={h.to} aria-label="{days(h)}, to" onchange={(e) => quiet(i, { to: e.currentTarget.value })} /></span></div>
          {/each}
        {/if}
        <h3>Speed</h3>
        <Switch label="Use the graphics card" on={s.card} set={flag('card')} />
      {:else if open === 'alerts'}
        <Switch label="When something is wrong" on={s.alerts} set={flag('alerts')} />
        <Switch label="When there is a question for you" on={s.phone} set={flag('phone')} />
        <div class="hours"><b>Not between</b><span class="span"><input type="time" value={s.phone_from} aria-label="No alerts from" onchange={(e) => put({ phone_from: e.currentTarget.value })} /><span>and</span><input type="time" value={s.phone_to} aria-label="No alerts until" onchange={(e) => put({ phone_to: e.currentTarget.value })} /></span></div>
        <div class="line"><button class="btn" type="button" onclick={test} disabled={tested === 'Sending'}>Send a test</button><span role="status">{tested}</span></div>
      {:else if open === 'app'}
        <h3>Colours</h3>
        <div class="sws" role="radiogroup" aria-label="Colours">
          <button class="sw" type="button" role="radio" aria-checked={theme.choice === 'auto'} onclick={() => setTheme('auto')}><span class="scene two"><i data-theme="lucent-dark"></i><i data-theme="lucent-light"></i></span><small>Follow my device</small></button>
          {#each THEMES as t (t.id)}<button class="sw" type="button" role="radio" aria-checked={theme.choice === t.id} onclick={() => setTheme(t.id)}><span class="scene" data-theme={t.id}><i></i><i></i><i></i></span><small>{t.name}{t.light && THEMES.some((o) => o.name === t.name && !o.light) ? ' light' : ''}</small></button>{/each}
        </div>
        <p class="ver">Reprise {s.version}</p>
      {:else if open === 'expert'}
        <p class="empty">Log, work list and limits come with the real build.</p>
      {/if}
    </section>
  </div>
{/if}
