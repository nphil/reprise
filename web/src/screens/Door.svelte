<script lang="ts">
  import { post } from '../lib/api';
  import type { Me } from '../lib/types';
  import { task } from '../lib/use.svelte';
  import Icon from '../ui/Icon.svelte';
  import Mark from '../ui/Mark.svelte';

  /** Signing in, or the very first time making the one account. */
  let { me }: { me: Me } = $props();
  let username = $state('');
  let password = $state('');
  let again = $state('');
  const work = task();
  const making = $derived(me.needs_account);
  const wrong = $derived(making && !!again && again !== password);
  async function enter(e: SubmitEvent) {
    e.preventDefault();
    const ok = await work.run('enter', () => (making ? post('/api/app/account', { username, password }) : post('/api/auth/login', { username, password, remember: true })));
    if (ok) location.reload(); // a new session has a new key, and that comes with the page
  }
</script>

<div class="door">
  <Mark />
  {#if me.damaged}
    <h1>The account file is damaged</h1>
    <p>Put back <code>auth.json</code> from a backup in Reprise's config folder, or delete it to make a new account, then start Reprise again.</p>
  {:else}
    <h1>{making ? 'Make your account' : 'Reprise'}</h1>
    <form onsubmit={enter}>
      <label class="field"><b>Name</b><span class="in"><input name="username" autocomplete="username" autocapitalize="none" spellcheck="false" required bind:value={username} /></span></label>
      <label class="field"><b>Password</b><span class="in"><input name="password" type="password" autocomplete={making ? 'new-password' : 'current-password'} minlength={making ? 8 : undefined} required bind:value={password} /></span></label>
      {#if making}<label class="field"><b>Password again</b><span class="in"><input type="password" autocomplete="new-password" required bind:value={again} /></span></label>{/if}
      {#if work.failed || wrong}<p class="bad" role="alert"><Icon name="triangle-alert" />{wrong ? 'The two are not the same.' : work.failed}</p>{/if}
      <button class="btn primary" disabled={!!work.busy || wrong || (making && !again)} aria-busy={!!work.busy}>{making ? 'Go on' : 'Sign in'}</button>
    </form>
  {/if}
</div>
