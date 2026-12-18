/* Reprise · Review a season or fix a skip for one exact media version. */
(function () {
  'use strict';

  const API = '/api/reprise';
  const root = document.getElementById('apRoot');
  if (!root) return;
  const Clip = window.RepriseClip;
  const $ = id => document.getElementById(id);
  const fmt = Clip.fmt;
  const queueEl = $('apQueue'), reviewEl = $('apReview'), noticeEl = $('apNotice'), subEl = $('apSub'), sentEl = $('apSent'), accuracyEl = $('apAccuracy'), titleEl = $('apTitle');

  const state = { sent: [], review: null, route: 0, sending: false, score: null, clearedRemovals: new Set() };

  /* ── small helpers ────────────────────────────────────────────────────────────────────────────────────────── */
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  };
  const icon = name => { const i = el('i', 'bi bi-' + name); i.setAttribute('aria-hidden', 'true'); return i; };
  const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many || one + 's');
  const keyOf = (show, season) => JSON.stringify([show, season]);
  const seasonUrl = (show, season) => '/approvals/season?show=' + encodeURIComponent(show) + '&season=' + season;
  const KIND = { intro: 'Intro', credits: 'Credits' };

  function scopeHref(scope, hash = '') {
    const params = new URLSearchParams();
    if (scope.show && Number.isInteger(scope.season)) {
      params.set('show', scope.show);
      params.set('season', scope.season);
    }
    if (scope.episode) params.set('episode_id', scope.episode);
    if (scope.kind) params.set('kind', scope.kind);
    const query = params.toString();
    return location.pathname + (query ? '?' + query : '') + hash;
  }

  function libraryLink(scope = {}) {
    const url = new URL(root.dataset.libraryUrl, location.origin);
    if (scope.show) url.searchParams.set('show', scope.show);
    if (Number.isInteger(scope.season)) url.searchParams.set('season', scope.season);
    if (scope.episode) {
      url.searchParams.set('open', scope.episode);
      if (scope.kind) url.searchParams.set('kind', scope.kind);
      url.hash = 'fix';
    }
    const link = el('a', 'lu-btn', scope.episode ? 'Fix in Library' : 'Open Library');
    link.href = url.pathname + url.search + url.hash;
    return link;
  }

  function viewLink(text, href, opts = {}) {
    const link = el('a', opts.cls || 'lu-btn');
    link.href = href;
    if (opts.icon) link.append(icon(opts.icon));
    link.append(el('span', null, text));
    link.addEventListener('click', event => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      const here = location.pathname + location.search + location.hash;
      if (here === href) return;
      if (opts.back && history.state?.reviewFrom === href) { history.back(); return; }
      if (opts.back) history.replaceState(null, '', href);
      else history.pushState({ reviewFrom: here }, '', href);
      loadRoute(opts.plan);
    });
    return link;
  }

  /* 1 min 3 s: a length in whole seconds, for a plain sentence. */
  function length(ms) {
    const total = Math.round(Math.abs(ms) / 1000);
    if (total < 60) return total + ' s';
    const minutes = Math.floor(total / 60), rest = total % 60;
    return minutes + ' min' + (rest ? ' ' + rest + ' s' : '');
  }
  function counts(sure, needs, ready) {
    return [
      sure ? plural(sure, 'high-confidence skip') : '',
      needs ? plural(needs, 'skip') + ' to check' : '',
      ready ? plural(ready, 'episode') + ' ready to send' : '',
    ].filter(Boolean).join(' · ');
  }

  /* "12 items need you (down from 30 last week)": the one figure the page opens with. `trend` is what the server
     knows of the size a week ago (null before it has a day of history). */
  function headline(items, ready, trend) {
    let text = items
      ? plural(items, 'item') + (items === 1 ? ' needs' : ' need') + ' you'
      : 'Nothing needs you right now';
    if (trend && trend.was !== null && trend.was !== undefined) {
      const when = trend.days >= 6 ? 'last week' : trend.days === 1 ? 'yesterday' : trend.days + ' days ago';
      text += trend.was > items ? ' (down from ' + trend.was + ' ' + when + ')'
        : trend.was < items ? ' (up from ' + trend.was + ' ' + when + ')'
        : ' (same as ' + when + ')';
    }
    return text + (ready ? ' · ' + plural(ready, 'episode') + ' ready to send' : '');
  }

  function button(text, opts = {}) {
    const b = el('button', 'lu-btn' + (opts.cls ? ' ' + opts.cls : ''));
    b.type = 'button';
    if (opts.icon) b.append(icon(opts.icon));
    b.append(el('span', null, text));
    if (opts.key) b.append(el('kbd', 'lu-kbd', opts.key));
    if (opts.act) b.dataset.act = opts.act;
    return b;
  }
  function iconButton(name, label, act) {
    const b = el('button', 'lu-iconbtn');
    b.type = 'button'; b.title = label; b.setAttribute('aria-label', label);
    b.append(icon(name));
    if (act) b.dataset.act = act;
    return b;
  }
  function glyph(name, tone, extra) {
    const tile = el('span', 'lu-gt ' + (tone || '') + (extra ? ' ' + extra : ''));
    tile.setAttribute('aria-hidden', 'true');
    tile.append(icon(name));
    return tile;
  }

  async function api(path, body) {
    const response = await fetch(API + path, body === undefined ? { signal: AbortSignal.timeout(60000) } : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    let data = {};
    try { data = await response.json(); } catch (_) { /* an empty or non-JSON answer */ }
    if (!response.ok) {
      const said = data.error || data.message || '';
      const error = new Error(response.status === 401
        ? 'You were signed out. Reload this page to sign in again.'
        : /refresh and try again/i.test(said) ? 'This changed while you were looking at it.' : said || 'Something went wrong (' + response.status + ').');
      error.status = response.status;
      throw error;
    }
    return data;
  }

  /* Run a button's job once at a time; any failure becomes a plain message. */
  async function act(btn, job) {
    if (btn.getAttribute('aria-busy') === 'true') return;
    btn.setAttribute('aria-busy', 'true');
    try { await job(); } catch (error) { toast(error.message, { tone: 'bad' }); } finally { btn.removeAttribute('aria-busy'); }
  }

  let toastTimer = 0;
  function toast(text, opts = {}) {
    const box = $('apToasts');
    box.replaceChildren();
    const item = el('div', 'lu-toast');
    if (opts.tone === 'bad') { const mark = icon('exclamation-triangle'); mark.classList.add('lu-bad'); item.append(mark); }
    item.append(el('span', 'lu-grow', text));
    if (opts.undo) {
      const undoButton = el('button', 'lu-linkbtn', 'Undo');
      undoButton.type = 'button';
      undoButton.addEventListener('click', () => { item.remove(); opts.undo(); });
      item.append(undoButton);
    }
    box.append(item);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => item.remove(), opts.ms || (opts.tone === 'bad' ? 9000 : 6000));
  }

  function showView(view) {
    root.dataset.view = view;
    queueEl.hidden = view !== 'queue';
    reviewEl.hidden = view === 'queue';
  }

  /* ═══ The queue ═══════════════════════════════════════════════════════════════════════════════════════════════ */
  /* The list is shown as soon as there is any: the one this tab kept last time at once, then the server's saved one
   * (it answers without waiting for Plex), and again in place when a fresh one is ready. Only a first visit waits. */
  const QUEUE_KEY = 'reprise.approve.queue';
  const sleep = ms => new Promise(done => setTimeout(done, ms));
  function keptQueue() {
    try { return JSON.parse(localStorage.getItem(QUEUE_KEY)); } catch (_) { return null; }
  }
  async function loadQueue(route) {
    queueEl.setAttribute('aria-busy', 'true');
    const kept = keptQueue();
    let shown = null;   // what the server last said and the page drew; the kept list only holds the place until then
    if (kept?.shows) renderQueue(kept, true); else renderSkeleton();
    try {
      for (let tries = 0; tries < 40; tries += 1) {
        const queue = await api('/approvals');
        if (route !== state.route) return;
        renderNotice(queue.sending);
        if (!shown || queue.as_of !== shown.as_of || queue.refreshing !== shown.refreshing || queue.sending?.enabled !== shown.sending?.enabled) {
          renderQueue(queue, queue.refreshing);
        }
        shown = queue;
        try { localStorage.setItem(QUEUE_KEY, JSON.stringify(queue)); } catch (_) { /* a full or blocked store only costs the head start */ }
        if (!queue.refreshing) break;
        await sleep(tries < 4 ? 1000 : 3000);
        if (route !== state.route) return;
      }
    } catch (error) {
      if (route === state.route && !shown) renderLoadError(error);
    } finally {
      if (route === state.route) queueEl.setAttribute('aria-busy', 'false');
    }
  }

  function renderSkeleton() {
    subEl.textContent = 'Loading seasons…';
    queueEl.replaceChildren(...[0, 1].map(() => {
      const panel = el('div', 'lu-panel');
      const rows = el('div', 'ap-skel');
      for (const width of ['38%', '72%', '54%']) { const line = el('span', 'lu-skel'); line.style.width = width; rows.append(line); }
      panel.append(rows);
      return panel;
    }));
  }

  function renderLoadError(error) {
    subEl.textContent = '';
    const banner = el('div', 'lu-banner lu-bad');
    const body = el('div', 'lu-col lu-grow');
    body.append(el('b', 'lu-h', 'Couldn’t load Review'), el('span', 'lu-muted', error.message));
    const again = button('Try again', { icon: 'arrow-repeat' });
    again.addEventListener('click', () => loadRoute());
    const actions = el('div', 'lu-actions'); actions.append(again);
    body.append(actions);
    banner.append(glyph('exclamation-triangle', 'lu-bad'), body);
    queueEl.replaceChildren(banner);
  }

  function renderNotice(sending) {
    noticeEl.replaceChildren();
    if (!sending || sending.enabled) return;
    const note = el('p', 'ap-sending-note lu-muted', sending.available
      ? 'Review only · Approvals stay in Reprise.'
      : 'Review only · Sending to Plex is unavailable on this install.');
    if (sending.available) {
      const link = el('a', 'lu-btn lu-quiet', 'Sharing');
      link.href = root.dataset.sharingUrl;
      note.append(link);
    }
    noticeEl.append(note);
  }

  function renderQueue(queue, updating) {
    const { items, ready } = queue.totals;
    subEl.textContent = headline(items, ready, queue.trend) + (updating ? ' · updating…' : '');
    if (!queue.shows.length) { queueEl.replaceChildren(emptyState()); return; }
    queueEl.replaceChildren(...queue.shows.map(showPanel));
  }

  function emptyState() {
    const box = el('div', 'lu-panel ap-empty lu-enter');
    const text = el('div', 'lu-col');
    text.append(el('h2', 'lu-title', 'Nothing to review'),
      el('p', 'lu-muted lu-measure', 'Analyze a season in Library to find intros and credits.'));
    const open = libraryLink();
    open.classList.add('lu-primary');
    box.append(glyph('inbox', 'lu-acc', 'lu-big'), text, open);
    return box;
  }

  function showPanel(show) {
    const panel = el('section', 'lu-panel ap-show');
    const head = el('div', 'lu-panel-head');
    head.append(el('h2', 'lu-title lu-grow', show.show));
    if (show.seasons.length > 1) head.append(el('span', 'lu-cap lu-muted', plural(show.seasons.length, 'season')));
    const list = el('div', 'ap-seasons lu-divide');
    list.append(...show.seasons.map(seasonRow));
    panel.append(head, list);
    return panel;
  }

  function seasonRow(season) {
    const row = el('article', 'ap-season');
    const detail = el('div', 'lu-col');
    detail.append(el('h3', 'lu-h', season.label),
      el('p', 'lu-muted lu-cap', counts(season.sure, season.needs, season.ready)));
    row.append(detail);
    if (Number.isInteger(season.season)) {
      const open = viewLink('Review season', scopeHref(season), { icon: 'chevron-right' });
      open.setAttribute('aria-label', 'Review season: ' + season.show + ', ' + season.label);
      row.append(open);
    } else {
      detail.append(el('p', 'lu-cap lu-muted', 'Open these episodes in Library to review them.'));
      row.append(libraryLink(season));
    }
    return row;
  }

  function backToQueue() {
    return viewLink('All seasons', scopeHref({}), { back: true, icon: 'arrow-left' });
  }

  function planDetails(plan, group) {
    const details = el('details', 'ap-plan');
    details.append(el('summary', null, 'What changes in Plex'));
    const lines = [...plan.changes[group].lines];
    if (plan.plex.status !== 'read') lines.push('Plex’s current timings could not be fully checked.');
    if (lines.length) {
      const list = el('ul');
      for (const line of lines) list.append(el('li', null, line));
      details.append(list);
    }
    details.hidden = lines.length === 0;
    return details;
  }

  async function sendSeason(plan, scope, toPlex) {
    const result = await api('/approvals/send', { show: plan.show, season: plan.season, scope, to_plex: toPlex });
    remember(result, plan);
  }

  function sendButton(plan, scope, primary, after) {
    const sure = scope === 'sure';
    const toPlex = !sure || plan.sending.enabled;
    const text = sure
      ? (toPlex ? 'Approve & send ' : 'Approve ') + plural(plan.sure.length, 'high-confidence skip')
      : 'Send skips for ' + plural(plan.ready.length, 'episode') + ' to Plex';
    const send = button(text, { cls: primary ? 'lu-primary' : 'lu-quiet', icon: toPlex ? 'send' : 'check2-all' });
    send.disabled = !sure && !plan.sending.enabled;
    send.addEventListener('click', () => act(send, async () => {
      if (state.sending) return;
      const route = state.route;
      state.sending = true;
      try { await sendSeason(plan, scope, toPlex); }
      finally { state.sending = false; }
      if (route === state.route) after();
    }));
    return send;
  }

  function backToSeason(scope) {
    return viewLink('Back to season', scopeHref({ show: scope.show, season: scope.season }), { back: true, icon: 'arrow-left' });
  }

  function renderSeason(plan, scopedEpisode) {
    const top = el('div', 'ap-top');
    top.append(scopedEpisode ? backToSeason(plan) : backToQueue());
    const panel = el('section', 'lu-panel ap-season-work');
    const heading = el('h2', 'lu-title', plan.show + ' · ' + plan.label); heading.tabIndex = -1;
    panel.append(heading);
    if (scopedEpisode) {
      panel.append(el('p', 'lu-muted', 'No pending skip matches this episode. Open it in Library to check saved timings or undo an earlier send.'), libraryLink(scopedEpisode));
    } else if (!plan.sure.length && !plan.needs.length && !plan.ready.length) {
      panel.append(el('p', 'lu-muted', 'Nothing to review in this season.'), libraryLink(plan));
    }
    if (!scopedEpisode) {
      function step(label, action, details) {
        const row = el('div', 'ap-season ap-step');
        const text = el('div', 'lu-col');
        text.append(el('h3', 'lu-h', label));
        if (details) text.append(details);
        row.append(text, action);
        panel.append(row);
      }
      if (plan.needs.length) {
        step('Check the suggested timings', viewLink('Review ' + plural(plan.needs.length, 'skip'), scopeHref(plan, '#review'),
          { cls: 'lu-btn lu-primary', icon: 'eye', plan }));
        const first = plan.needs[0];
        if (!navigator.connection?.saveData) {
          Clip.prefetch(first.media_version_id, first.start_ms); Clip.prefetch(first.media_version_id, first.end_ms);
        }
      }
      if (plan.sure.length) {
        step('High-confidence suggestions', sendButton(plan, 'sure', !plan.needs.length, loadRoute), planDetails(plan, 'sure'));
      }
      if (plan.ready.length) {
        const waiting = plan.ready.filter(item => item.queued).length;   // Reprise is already trying these by itself
        step(waiting ? 'Approved, will be sent automatically' : 'Approved, not sent',
          sendButton(plan, 'approved', !plan.needs.length && !plan.sure.length, loadRoute), planDetails(plan, 'ready'));
      }
      const candidates = [...plan.needs, ...plan.sure];
      if (candidates.length) {
        const details = el('details', 'ap-episode-links');
        details.append(el('summary', null, 'Fix a specific skip'));
        const list = el('ul');
        for (const item of candidates) {
          const li = el('li');
          li.append(viewLink(item.label + (item.title ? ' · ' + item.title : '') + ' · ' + KIND[item.kind],
            scopeHref({ ...plan, episode: item.media_version_id, kind: item.kind }, '#fix'), { cls: 'lu-btn lu-quiet', plan }));
          list.append(li);
        }
        details.append(list);
        panel.append(details);
      }
    }
    reviewEl.replaceChildren(top, panel);
    heading.focus({ preventScroll: true });
  }

  /* ── what was just done, and its Undo ─────────────────────────────────────────────────────────────────────── */
  function skipCount(list) { return (list || []).reduce((n, entry) => n + (entry.kinds || []).length, 0); }

  function remember(result, season) {
    state.sent.unshift({ result, label: result.show + ' · ' + (season.label || 'Season ' + result.season), undone: null, busy: false });
    renderSent();
    sentEl.scrollIntoView({ block: 'nearest' });   // on a phone the tray sits at the end of the page: bring the new result (and its Undo) into view
  }

  function sentView(entry) {
    const r = entry.result;
    const approvedSkips = skipCount(r.approved);
    const trouble = r.failed.length > 0 || Boolean(r.stopped);
    const queued = r.failed.filter(f => f.queued).length;   // approved and kept: Reprise sends these by itself later
    const view = { tone: 'lu-pos', mark: 'send-check', title: '', detail: [entry.label], more: [], canUndo: false };
    if (entry.undone) {
      view.mark = 'arrow-counterclockwise'; view.tone = entry.undone.failed.length ? 'lu-warn' : 'lu-pos';
      view.title = entry.undone.failed.length
        ? 'Restored ' + plural(entry.undone.restored.length, 'episode') + '; ' + plural(entry.undone.failed.length, 'episode') + ' could not be restored'
        : 'Undone';
      view.more = entry.undone.failed.map(f => f.label + ': ' + f.reason);
      view.canUndo = entry.undone.failed.length > 0;
      return view;
    }
    if (entry.auto) {   // sent by Reprise itself, one row for a whole season: there is only ever a send to undo
      const counts = { intro: 0, credits: 0 }, words = { intro: ['intro', 'intros'], credits: ['ending', 'endings'] };
      for (const sent of r.sent) for (const kind of sent.kinds) counts[kind] += 1;
      view.title = 'Sent ' + ['intro', 'credits'].filter(kind => counts[kind]).map(kind => plural(counts[kind], ...words[kind])).join(' and ') + ' to Plex automatically';
      if (r.sent.length > 1) view.detail.push(plural(r.sent.length, 'episode'));
      view.detail.push(whenSent(entry.auto.sent_at));
      view.fresh = entry.auto.unread > 0;
      view.canUndo = true;
      return view;
    }
    if (r.removed) {   // Plex’s own skip was taken out by the owner: one row, with the Undo that puts it back
      view.title = 'Removed Plex’s ' + r.sent[0].kinds.map(kind => KIND[kind].toLowerCase()).join(' and ') + ' skip';
      view.detail.push(r.sent[0].label);
      if (r.backup) view.detail.push('Plex was backed up first');
      view.mark = 'x-circle';
      view.canUndo = r.sent.length > 0;
      return view;
    }
    if (r.sent.length) {
      view.title = 'Sent skips for ' + plural(r.sent.length, 'episode') + ' to Plex';
      if (r.backup) view.detail.push('Plex was backed up first');
      if (trouble) { view.tone = 'lu-warn'; view.mark = 'exclamation-circle'; }
    } else if (r.approved.length) {
      view.title = 'Approved ' + plural(approvedSkips, 'skip');
      view.detail.push(queued ? 'Saved · will be sent to Plex automatically' : r.failed.length ? 'Not sent' : (r.already || []).length ? 'Plex already has them' : 'Not sent · Review only');
      view.mark = 'check2-all'; view.tone = trouble ? 'lu-warn' : 'lu-pos';
    } else if ((r.already || []).length && !r.failed.length) {
      view.title = 'Plex already has these skips'; view.detail.push('Nothing to send'); view.mark = 'check2-all';
    } else if (queued) {
      view.title = 'Saved. It will be sent to Plex automatically'; view.tone = 'lu-warn'; view.mark = 'clock-history';
      view.detail.push('Plex couldn’t take it yet');
    } else {
      view.title = 'Nothing was sent'; view.tone = 'lu-warn'; view.mark = 'exclamation-circle';
    }
    if (r.stopped) view.more.push('Sending stopped early: ' + r.stopped);
    const shown = r.failed.slice(0, 4).map(f => f.label + ': ' + f.reason);
    view.more.push(...shown);
    if (r.failed.length > shown.length) view.more.push('and ' + (r.failed.length - shown.length) + ' more');
    view.canUndo = r.sent.length > 0 || r.approved.length > 0;
    return view;
  }

  /* "today", "yesterday", "3 days ago": when Reprise sent something, for a row's small print. */
  function whenSent(seconds) {
    const days = Math.floor((Date.now() / 1000 - seconds) / 86400);
    return days <= 0 ? 'today' : days === 1 ? 'yesterday' : days + ' days ago';
  }

  /* The list is kept on the server, so a row cleared here is gone on every screen. Nothing here touches Plex. */
  const autoIds = entries => entries.filter(entry => entry.auto).flatMap(entry => entry.auto.change_ids);
  async function clearNotices(entries, everything) {
    const ids = autoIds(entries);
    for (const entry of entries) if (entry.result.removed) state.clearedRemovals.add(entry.result.sent[0]?.change_id);
    state.sent = state.sent.filter(entry => !entries.includes(entry));
    renderSent();
    if (ids.length) {
      try { await api('/approvals/automatic/notices', everything ? { action: 'dismiss', all: true } : { action: 'dismiss', change_ids: ids.slice(0, 500) }); }
      catch (error) { toast(error.message + ' It will be back next time.', { tone: 'bad' }); await loadAutomatic(); return false; }
    }
    return true;
  }
  async function clearAll() {
    const count = state.sent.length;
    if (await clearNotices([...state.sent], true)) toast('Cleared ' + plural(count, 'notice') + '. Nothing was changed in Plex.');
  }
  async function markAllRead() {
    await api('/approvals/automatic/notices', { action: 'read', all: true });
    for (const entry of state.sent) if (entry.auto) entry.auto.unread = 0;
    renderSent();
  }

  function sentHead() {
    const fresh = state.sent.filter(entry => entry.auto && entry.auto.unread > 0).length;
    const head = el('div', 'ap-sent-head');
    const title = el('h2', 'lu-h lu-grow', 'Recent changes');
    title.id = 'automatic-sends';
    title.tabIndex = -1;
    if (state.sent.length) title.append(el('span', 'lu-cap lu-muted', plural(state.sent.length, 'notice') + (fresh ? ' · ' + fresh + ' new' : '')));
    const actions = el('div', 'ap-sent-tools');
    if (fresh) {
      const read = button('Mark all as read', { cls: 'lu-quiet', icon: 'check2-all' });
      read.addEventListener('click', () => act(read, markAllRead));
      actions.append(read);
    }
    if (state.sent.length) {
      const clear = button('Clear all', { cls: 'lu-quiet', icon: 'x-circle' });
      clear.addEventListener('click', () => act(clear, clearAll));
      actions.append(clear);
    }
    head.append(title, actions);
    return head;
  }

  function renderSent(emptyMessage = 'No recent changes.') {
    sentEl.hidden = state.sent.length === 0 && location.hash !== '#automatic-sends';
    if (sentEl.hidden) { sentEl.replaceChildren(); return; }
    const rows = state.sent.map(entry => {
      const view = sentView(entry);
      const row = el('div', 'ap-sent-row');
      const text = el('div', 'lu-col lu-grow');
      const title = el('b', 'lu-h', view.title);
      if (view.fresh) title.append(' ', el('span', 'ap-new', 'New'));
      text.append(title, el('span', 'lu-cap lu-muted', view.detail.join(' · ')));
      if (view.more.length) { const list = el('ul', 'ap-fails'); for (const line of view.more) list.append(el('li', null, line)); text.append(list); }
      if (entry.auto && !entry.undone && Number.isInteger(entry.result.season)) {
        const links = el('details', 'ap-episode-links');
        links.append(el('summary', null, 'Fix an episode'));
        const list = el('ul');
        for (const item of entry.result.sent) {
          const li = el('li');
          const link = libraryLink({
            show: entry.result.show, season: entry.result.season, episode: item.media_version_id,
            kind: item.kinds.length === 1 ? item.kinds[0] : '',
          });
          link.classList.add('lu-quiet');
          link.textContent = item.label;
          li.append(link);
          list.append(li);
        }
        links.append(list);
        text.append(links);
      }
      const actions = el('div', 'ap-sent-actions');
      if (view.canUndo) {
        const undo = button('Undo', { icon: 'arrow-counterclockwise' });
        undo.addEventListener('click', () => act(undo, () => undoSent(entry)));
        actions.append(undo);
      }
      const close = iconButton('x-lg', entry.auto ? 'Clear this notice' : 'Dismiss');
      close.addEventListener('click', () => clearNotices([entry], false));
      actions.append(close);
      row.append(glyph(view.mark, view.tone), text, actions);
      return row;
    });
    sentEl.replaceChildren(sentHead(), ...(rows.length ? rows : [el('p', 'lu-muted', emptyMessage)]));
  }

  async function undoSent(entry) {
    const r = entry.result;
    const unsent = (r.approved || []).filter(a => !r.sent.some(s => s.media_version_id === a.media_version_id));
    const changes = [...r.sent, ...unsent].map(c => ({
      media_version_id: c.media_version_id, change_id: c.change_id || null, span_ids: c.span_ids || [], label: c.label,
    }));
    const answer = await api('/approvals/undo', { changes });
    entry.undone = answer;
    if (answer.failed.length) {   // only what could not be put back stays undoable
      const left = new Set(answer.failed.map(f => f.media_version_id));
      r.sent = r.sent.filter(s => left.has(s.media_version_id));
      r.approved = (r.approved || []).filter(a => left.has(a.media_version_id));
    }
    renderSent();
    loadRoute();
  }

  /* What Reprise sent by itself (kept in Plex, newest first) joins the tray as one row for each show and season, so a
     season of sends is one notice, not twenty. Reading and clearing them is kept on the server (/approvals/automatic/notices). */
  function autoGroups(items) {
    const groups = new Map();
    for (const item of items) {
      const key = keyOf(item.show || '', item.season == null ? '' : item.season);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    return [...groups.values()].map(list => {
      const first = list[0];
      const place = [first.show || 'An episode', first.season == null ? null : 'Season ' + first.season];
      const sent = list.map(item => ({ media_version_id: item.media_version_id, change_id: item.change_id, span_ids: item.span_ids || [], label: item.label, kinds: item.kinds || [] }));
      return {
        result: { show: first.show, season: first.season, sent, approved: [], failed: [], stopped: null, backup: null },
        label: place.filter(Boolean).join(' · '), undone: null, busy: false,
        auto: { change_ids: list.map(item => item.change_id), sent_at: first.sent_at || 0, unread: list.filter(item => !item.read).length },
      };
    });
  }
  function removalEntries(list) {
    return list.map(item => ({
      result: {
        show: item.show, season: item.season, removed: true, approved: [], failed: [], stopped: null, backup: null,
        sent: [{ media_version_id: item.media_version_id, change_id: item.change_id, kinds: item.kinds, label: item.label, span_ids: [] }],
      },
      label: [item.show || 'An episode', item.season == null ? null : 'Season ' + item.season].filter(Boolean).join(' · '),
      undone: null, busy: false,
    }));
  }
  async function loadAutomatic() {
    let found, removedFound;
    try { const answer = await api('/approvals/automatic'); found = answer.sent || []; removedFound = answer.removed || []; }
    catch (_) {
      renderSent('Couldn’t load recent changes.');
      return;
    }
    // Plex skips the owner took out stay listed (with their Undo) after a reload, unless this page already shows or cleared them
    const shown = new Set([...state.clearedRemovals, ...state.sent.filter(entry => entry.result.removed).map(entry => entry.result.sent[0]?.change_id)]);
    const mine = [...state.sent.filter(entry => !entry.auto), ...removalEntries(removedFound.filter(item => !shown.has(item.change_id)))];
    const kept = state.sent.filter(entry => entry.auto && entry.undone);
    const known = new Set(kept.flatMap(entry => entry.auto.change_ids));
    const fresh = autoGroups(found.filter(item => !known.has(item.change_id)));
    const auto = [...kept, ...fresh].sort((a, b) => b.auto.sent_at - a.auto.sent_at);
    state.sent = [...mine, ...auto];
    renderSent();
  }
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') loadAutomatic(); });

  /* ═══ How often Reprise was right ══════════════════════════════════════════════════════════════════════════════
     The nightly check of Reprise's rules against the skips you confirmed (/accuracy): one plain figure, the shows where
     it waits for you, and its biggest misses. Nothing here can be changed; it only tells you how far to trust it. */
  const secondsOf = ms => { const s = Math.abs(ms) / 1000; return (s < 10 ? s.toFixed(1) : String(Math.round(s))) + ' s'; };
  function missLine(miss) {
    const parts = [];
    const start = miss.start_error_ms || 0, end = miss.end_error_ms || 0;
    if (Math.abs(start) >= 1000) parts.push('starts ' + secondsOf(start) + (start < 0 ? ' early' : ' late'));
    if (Math.abs(end) >= 1000) parts.push('ends ' + secondsOf(end) + (end < 0 ? ' early' : ' late'));
    const what = miss.problem === 'story cut' ? 'would have skipped part of the story'
      : miss.problem === 'wrong send' ? 'would have been wrong if sent by itself'
        : miss.problem === 'no answer' ? 'no answer' : '';
    const where = miss.title + ' S' + String(miss.season).padStart(2, '0') + 'E' + String(miss.episode).padStart(2, '0');
    return where + ' · ' + (KIND[miss.kind] || miss.kind) + ' · ' + [...parts, what].filter(Boolean).join(', ');
  }
  function scoreRows(score, all) {
    const line = el('p', 'ap-accuracy-line');
    line.append(el('b', null, Math.round(100 * all.right / all.answers) + '%'),
      ' of the skips you confirmed were found by Reprise to within a second (' + all.right + ' of ' + all.answers + ').');
    const rows = [line];
    if (all.sent) {
      rows.push(el('p', 'lu-muted', 'Of the ' + all.sent + ' it would have sent by itself, ' +
        (all.wrong_sends ? all.wrong_sends + ' would have been wrong' : 'none would have been wrong') +
        (all.story_cuts ? ', ' + plural(all.story_cuts, 'cut', 'cuts') + ' into the story' : '') + '.'));
    }
    const held = score.shows.filter(item => item.paused.length);
    if (held.length) {
      const list = el('ul');
      for (const item of held) list.append(el('li', null, item.title + ': ' + item.paused.map(kind => (KIND[kind] || kind).toLowerCase()).join(' and ') + ' wait for you'));
      rows.push(el('p', 'lu-muted', 'Reprise’s recent answers did not match yours on these shows, so it sends nothing there by itself until they do:'), list);
    }
    if (score.misses.length) {
      const more = el('details', 'ap-episode-links');
      more.append(el('summary', null, 'Biggest misses'));
      const list = el('ul');
      for (const miss of score.misses.slice(0, 5)) list.append(el('li', null, missLine(miss)));
      more.append(list);
      rows.push(more);
    }
    return rows;
  }

  /* The newer abilities: each one only watches until its record on your own episodes says it may act, then tells you
     and turns itself on a day later. These rows say where each one stands and let you keep one off or turn one on. */
  const ABILITY_TONE = { watching: 'lu-inf', ready: 'lu-warn', on: 'lu-pos', kept_off: 'lu-muted', turned_off: 'lu-warn' };
  const ABILITY_NAME = { watching: 'Watching', ready: 'Ready', on: 'On', kept_off: 'Kept off', turned_off: 'Turned itself off' };
  function abilityRows(abilities) {
    const list = el('ul', 'ap-abilities');
    for (const item of abilities) {
      const row = el('li', 'ap-ability');
      row.dataset.ability = item.name;
      const words = el('div', 'lu-col lu-grow');
      const label = item.status === 'watching' && item.acts !== false
        ? 'Watching ' + Math.min(item.checked, item.needed) + '/' + item.needed : ABILITY_NAME[item.status] || item.status;
      const head = el('b', null, item.title + ' · ');
      head.append(el('span', ABILITY_TONE[item.status] || '', label));
      words.append(head, el('span', 'lu-cap lu-muted', 'It ' + item.does + '.'), el('span', 'lu-cap lu-muted', item.text));
      row.append(words);
      if (item.acts !== false) {
        const on = item.status === 'on' || item.status === 'ready';
        const control = button(on ? 'Keep it off' : 'Turn it on', { cls: 'lu-quiet', act: on ? 'ability-off' : 'ability-on' });
        control.dataset.ability = item.name;
        row.append(control);
      }
      list.append(row);
    }
    return list;
  }

  function renderAccuracy(score, abilities) {
    const all = score && score.overall;
    const scored = Boolean(all && all.answers), listed = Boolean(abilities && abilities.length);
    accuracyEl.hidden = !scored && !listed;
    if (accuracyEl.hidden) { accuracyEl.replaceChildren(); return; }
    const head = el('div', 'lu-panel-head');
    head.append(el('h2', 'lu-title lu-grow', 'How often Reprise was right'));
    if (scored) head.append(el('span', 'lu-cap lu-muted', 'Checked ' + new Date(score.at * 1000).toLocaleDateString() + ' against ' + plural(score.episodes, 'episode') + ' you confirmed'));
    const rows = scored ? scoreRows(score, all) : [];
    if (listed) {
      rows.push(el('p', 'lu-muted', 'Newer checks. Each one only watches until it has matched your own answers on enough episodes, then it tells you and turns itself on a day later.'), abilityRows(abilities));
    }
    const body = el('div', 'ap-accuracy-body');
    body.append(...rows);
    accuracyEl.replaceChildren(head, body);
  }
  async function loadAccuracy() {
    try { const data = await api('/accuracy'); state.score = data.score; renderAccuracy(data.score, data.abilities); }
    catch (_) { accuracyEl.hidden = true; }   // a figure that cannot be read is simply not shown
  }
  accuracyEl.addEventListener('click', event => {
    const control = event.target.closest('button[data-act^="ability-"]');
    if (!control) return;
    act(control, async () => {
      const on = control.dataset.act === 'ability-on';
      const data = await api('/abilities', { name: control.dataset.ability, on });
      toast(on ? 'Turned on.' : 'Kept off. It only watches.');
      renderAccuracy(state.score, data.abilities);
    });
  });

  /* ═══ The review: one by one ═══════════════════════════════════════════════════════════════════════════════════ */
  const startOf = item => (item.edit ? item.edit.start_ms : item.start_ms);
  const endOf = item => (item.edit ? item.edit.end_ms : item.end_ms);

  const SURENESS = {
    high: { tone: 'lu-pos', mark: 'patch-check', text: 'High confidence' },
    confirmed: { tone: 'lu-pos', mark: 'check2-all', text: 'Matched across episodes' },
    medium: { tone: 'lu-warn', mark: 'question-circle', text: 'Medium confidence' },
    low: { tone: 'lu-warn', mark: 'exclamation-circle', text: 'Low confidence' },
    correction: { tone: 'lu-warn', mark: 'arrow-left-right', text: 'Suggested correction' },
  };
  const sureness = item => SURENESS[item.how_sure] || { tone: 'lu-inf', mark: 'info-circle', text: 'From ' + item.source };

  function plexNote(item) {
    if (item.type === 'correction') return 'Your approved skip stays as it is unless you approve this. Nothing is sent to Plex either way.';
    if (item.story) {
      const now = 'Plex now skips ' + fmt(item.story.start_ms) + ' to ' + fmt(item.story.end_ms) + ' as credits. ';
      if (item.start_ms === item.story.start_ms && item.end_ms === item.story.end_ms) return now + 'Reprise has no other credits skip to offer here. Keeping Plex unchanged leaves it and stops asking.';
      return now + 'Approving and sending replaces every credits skip Plex has here with the one shown, so the skip over the story goes. Keeping Plex unchanged leaves that skip and stops asking.';
    }
    if (item.plex) return 'Plex now skips ' + fmt(item.plex.start_ms) + ' to ' + fmt(item.plex.end_ms) + '. Keeping Plex unchanged won’t remove that skip.';
    if (item.change === 'new') return 'Plex has no ' + KIND[item.kind].toLowerCase() + ' skip.';
    return 'Plex’s current timing is unavailable. Keeping Plex unchanged won’t remove any existing skip.';
  }

  async function loadRoute(openPlan) {
    const route = ++state.route;
    teardownClips();
    state.review = null;
    reviewEl.replaceChildren();
    if ($('apToasts').querySelector('button')) $('apToasts').replaceChildren();
    reviewEl.classList.remove('is-busy');
    noticeEl.replaceChildren();
    const params = new URLSearchParams(location.search);
    const number = params.get('season') || '';
    const scope = {
      show: params.get('show') || '', season: /^\d{1,4}$/.test(number) ? Number(number) : null,
      episode: params.get('episode_id') || '', kind: params.get('kind') || '',
    };
    if (!scope.show || scope.season === null) {
      if (scope.episode) {
        showView('season');
        renderSeasonError('No season was specified for this episode.', scope);
        return;
      }
      showView('queue');
      const activity = location.hash === '#automatic-sends';
      renderSent(activity ? 'Loading recent changes…' : undefined);
      await Promise.all([loadQueue(route), activity ? loadAutomatic() : undefined]);
      if (route === state.route) {
        if (activity) $('automatic-sends')?.focus();
        else titleEl.focus({ preventScroll: true });
      }
      return;
    }
    const manual = scope.episode || location.hash === '#review';
    showView(manual ? 'review' : 'season');
    renderReviewWait('Loading ' + scope.show + ', Season ' + scope.season + '…', manual ? scope : null);
    try {
      // Going from the season straight into one of its skips needs no second library/Plex read.
      const plan = manual && openPlan?.show === scope.show && openPlan.season === scope.season
        ? openPlan : await api(seasonUrl(scope.show, scope.season));
      if (state.route !== route) return;
      renderNotice(plan.sending);
      const items = scope.episode
        ? [...plan.needs, ...plan.sure].filter(item => item.media_version_id === scope.episode && (!scope.kind || item.kind === scope.kind))
        : plan.needs;
      if (!manual || !items.length) {
        showView('season');
        renderSeason(plan, scope.episode ? scope : null);
        return;
      }
      state.review = {
        ...scope, show: plan.show, label: plan.label, items: items.map(i => ({ ...i, edit: null })),
        index: 0, history: [], busy: false, adjusting: location.hash === '#fix', active: 'start',
        revs: new Map(items.map(i => [i.media_version_id, i.revision])),
      };
      renderReview();
    } catch (error) {
      if (state.route === route) renderSeasonError(error.message, scope);
    }
  }

  function renderReviewWait(text, scope) {
    const box = el('div', 'lu-panel ap-wait');
    const line = el('span', 'lu-skel'); line.style.width = '46%';
    box.append(el('p', 'lu-muted', text), line);
    reviewEl.replaceChildren(scope ? backToSeason(scope) : backToQueue(), box);
  }

  function renderSeasonError(message, scope) {
    const box = el('div', 'lu-banner lu-bad');
    const body = el('div', 'lu-col lu-grow');
    body.append(el('b', 'lu-h', 'Couldn’t open this review'), el('p', 'lu-muted', message));
    const actions = el('div', 'lu-actions');
    if (scope.show && scope.season !== null) {
      const retry = button('Try again', { icon: 'arrow-repeat' }); retry.addEventListener('click', loadRoute);
      actions.append(retry);
    }
    if (scope.episode) actions.append(libraryLink(scope));
    body.append(actions);
    box.append(glyph('exclamation-triangle', 'lu-bad'), body);
    reviewEl.replaceChildren(backToQueue(), box);
  }

  window.addEventListener('popstate', loadRoute);

  /* The choice tray floats over the bottom of the page. Whatever the browser scrolls into view (a focused nudge button,
   * a jump to a control) must stop above it, so the page keeps scroll room equal to the tray and what sits below it. */
  function keepClearOfTray(rv, tray) {
    const html = document.documentElement;
    const sync = () => {
      const below = Number.parseFloat(getComputedStyle(tray).bottom) || 0;
      html.style.scrollPaddingBottom = Math.ceil(tray.offsetHeight + below + 16) + 'px';
    };
    rv.tray = new ResizeObserver(sync);
    rv.tray.observe(tray);
    rv.tray.observe(html);
    sync();
  }

  function teardownClips() {
    const rv = state.review;
    if (!rv) return;
    if (rv.clips) { rv.clips.start.destroy(); rv.clips.end.destroy(); rv.clips = null; }
    if (rv.tray) { rv.tray.disconnect(); rv.tray = null; document.documentElement.style.removeProperty('scroll-padding-bottom'); }
  }

  /* ── removing Plex’s own skip: the button, the one-line account, and a confirm step before anything is written ─── */
  const removable = item => item.type !== 'correction' && Array.isArray(item.plex_markers) && item.plex_markers.length > 0;
  function removeSentence(item) {
    const word = KIND[item.kind].toLowerCase();
    const spans = item.plex_markers.map(m => fmt(m.start_ms) + ' to ' + fmt(m.end_ms));
    return 'Removes Plex’s ' + (spans.length === 1 ? word + ' skip ' + spans[0] : spans.length + ' ' + word + ' skips (' + spans.join(', ') + ')')
      + '. This episode will have no ' + word + ' skip.';
  }

  /* The bottom bar of one card: the choices, or (after "Remove Plex’s skip") the question that has to be answered first. */
  function trayRow(rv, item, fix) {
    const row = el('div', 'lu-trow');
    const sum = el('div', 'lu-tsum');
    const buttons = el('div', 'ap-buttons');
    if (rv.confirming && removable(item)) {
      sum.append(el('b', null, 'Remove Plex’s ' + KIND[item.kind].toLowerCase() + ' skip?'), el('span', 'ap-times', removeSentence(item)));
      buttons.append(button('Remove from Plex', { cls: 'lu-danger', icon: 'x-circle', key: 'R', act: 'remove-yes' }),
        button('Cancel', { key: 'Esc', act: 'remove-no' }));
      row.append(sum, buttons);
      return row;
    }
    sum.append(el('b', null, KIND[item.kind] + (fix ? ' correction' : item.redetected ? ' skip Plex put back' : ' skip')));
    const times = el('span', 'ap-times'); times.id = 'apTimes';
    sum.append(times);
    if (item.redetected) {   // nothing of Reprise’s to approve here: keep Plex’s skip, or take it out again
      buttons.append(button('Keep Plex’s skip', { cls: 'lu-primary', icon: 'check2', key: 'K', act: 'keep' }));
    } else {
      const adjust = button('Adjust timings', { icon: 'sliders', key: 'A', act: 'adjust' });
      adjust.setAttribute('aria-pressed', String(rv.adjusting));
      buttons.append(button(fix ? 'Approve correction' : 'Approve skip', { cls: 'lu-primary', icon: 'check2', key: 'S', act: 'skip' }),
        button(fix ? 'Keep my approval' : 'Keep Plex unchanged', { key: 'K', act: 'keep' }), adjust);
    }
    if (removable(item)) buttons.append(button('Remove Plex’s skip', { cls: 'lu-danger', icon: 'x-circle', key: 'R', act: 'remove' }));
    row.append(sum, buttons);
    return row;
  }

  function showConfirm(on) {
    const rv = state.review;
    if (!rv || rv.busy || rv.index >= rv.items.length) return false;
    const item = rv.items[rv.index];
    if (on && !removable(item)) return false;
    if (Boolean(rv.confirming) === on) return false;
    rv.confirming = on;
    const tray = reviewEl.querySelector('.ap-choose');
    tray.replaceChildren(trayRow(rv, item, item.type === 'correction'));
    paintTimes();
    tray.querySelector(on ? '[data-act="remove-yes"]' : '[data-act="remove"]')?.focus({ preventScroll: true });
    return true;
  }

  /* One request: Plex is backed up, the skip is taken out and read back, and the answer carries the Undo. */
  async function removePlexSkip() {
    const rv = state.review;
    if (!rv || rv.busy || !rv.confirming || rv.index >= rv.items.length) return;
    const item = rv.items[rv.index];
    rv.busy = true;
    reviewEl.classList.add('is-busy');
    try {
      const answer = await api('/approvals/decide', {
        media_version_id: item.media_version_id, expected_revision: rv.revs.get(item.media_version_id), kind: item.kind, decision: 'remove',
      });
      if (state.review !== rv) return;
      rv.revs.set(item.media_version_id, answer.revision);
      rv.history.push({ index: rv.index, item, decision: 'remove', undo: answer.undo });
      rv.confirming = false;
      rv.index += 1;
      rv.adjusting = location.hash === '#fix';
      rv.active = 'start';
      state.sent.unshift({
        result: {
          show: rv.show, season: rv.season, removed: true, approved: [], failed: [], stopped: null,
          sent: [{ media_version_id: item.media_version_id, change_id: answer.change_id, kinds: [item.kind], label: item.label, span_ids: [] }],
          backup: answer.backup,
        },
        label: rv.show + ' · ' + (rv.label || 'Season ' + rv.season), undone: null, busy: false,
      });
      renderSent();
      toast('Removed Plex’s ' + KIND[item.kind].toLowerCase() + ' skip. Plex was backed up first.', { undo: () => { if (state.review === rv) undoLast(); }, ms: 12000 });
      renderReview();
    } catch (error) {
      if (state.review !== rv) return;
      if (error.status === 409) {
        toast(error.message + ' Reloading this review.', { tone: 'bad' });
        loadRoute();
        return;
      }
      rv.confirming = false;
      renderReview();
      toast(error.message, { tone: 'bad' });
    } finally {
      if (state.review === rv) { rv.busy = false; reviewEl.classList.remove('is-busy'); }
    }
  }

  function renderReview() {
    const rv = state.review;
    if (!rv) return;
    if (rv.index >= rv.items.length) { renderDone(); return; }
    teardownClips();
    const item = rv.items[rv.index], total = rv.items.length, fix = item.type === 'correction';

    const top = el('div', 'ap-top');
    const where = el('div', 'lu-col lu-grow');
    where.append(el('span', 'lu-h', rv.show + ' · ' + rv.label),
      el('span', 'lu-cap lu-muted', 'Skip ' + (rv.index + 1) + ' of ' + total));
    const keys = iconButton('keyboard', 'Keyboard shortcuts', 'keys');
    keys.classList.add('ap-help'); keys.setAttribute('aria-expanded', 'false'); keys.setAttribute('aria-controls', 'apKeys');
    const undo = iconButton('arrow-counterclockwise', 'Undo the last choice', 'undo');
    undo.disabled = rv.history.length === 0;
    const back = backToSeason(rv); back.dataset.act = 'back';
    top.append(back, where, keys, undo);

    const bar = el('div', 'lu-bar');
    bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', 'Progress'); bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', String(total)); bar.setAttribute('aria-valuenow', String(rv.index));
    const fill = el('i'); fill.style.width = (rv.index / total) * 100 + '%'; bar.append(fill);

    const help = el('div', 'lu-panel ap-keys'); help.id = 'apKeys'; help.hidden = true;
    for (const [key, what] of [['S', 'Approve skip'], ['K', 'Keep Plex unchanged'], ['A', 'Open full timeline'], ['Space', 'Play the selected edge'],
      ['1 2', 'Pick the start or end'], ['← →', 'Move by 0.5 s (Shift: 2 s)'], ['C', 'Snap forward to the next cut'],
      ['R', 'Remove Plex’s skip (asks first)'], ['M', 'Approve all matching skips (when offered)'], ['U', 'Undo the last choice'], ['Esc', 'Back to season']]) {
      help.append(el('kbd', 'lu-kbd', key), el('span', 'lu-muted', what));
    }

    const card = el('article', 'lu-panel ap-card');
    card.dataset.adjusting = String(rv.adjusting);
    const mark = sureness(item);
    const head = el('div', 'ap-card-head');
    const heading = el('h2', 'lu-title', item.label + (item.title ? ' · ' + item.title : ''));
    heading.id = 'apCardTitle'; heading.tabIndex = -1;
    const badges = el('div', 'ap-badges');
    badges.append(el('span', 'lu-badge lu-acc', KIND[item.kind]));
    const sure = el('span', 'lu-badge ' + mark.tone); sure.append(icon(mark.mark), mark.text);
    badges.append(sure);
    if (item.source && item.source !== 'Reprise') badges.append(el('span', 'lu-cap lu-muted', item.source));
    head.append(heading, badges);
    card.append(head);
    if (fix) {
      const lead = el('div', 'ap-lead');
      lead.append(el('b', 'lu-h', 'Reprise thinks this approved skip is off'),
        el('p', 'lu-cap lu-muted', 'You approved ' + fmt(item.approved.start_ms) + ' to ' + fmt(item.approved.end_ms) + '. It changes only if you approve the correction.'));
      card.append(lead);
    }
    const batch = fix ? null : matching(rv);
    if (batch) card.append(batchPanel(item, batch));

    const clips = el('div', 'ap-clips');
    const boxes = {};
    for (const [side, title] of [['start', edgeTitle(item, 'start', startOf(item))], ['end', edgeTitle(item, 'end', endOf(item))]]) {
      const box = el('div', 'ap-edge'); box.dataset.side = side;
      box.append(el('span', 'lu-h ap-edge-title', title));
      boxes[side] = el('div'); box.append(boxes[side]);
      if (fix) box.append(approvedStill(item, side));
      box.addEventListener('focusin', () => pick(side));
      box.addEventListener('pointerdown', () => pick(side));
      clips.append(box);
    }
    card.append(clips);
    const controls = el('div', 'ap-boundary-controls');
    const switcher = el('div', 'lu-seg'); switcher.setAttribute('role', 'group'); switcher.setAttribute('aria-label', 'Choose a timing to move');
    for (const side of ['start', 'end']) {
      const control = el('button', null, 'Move ' + side); control.type = 'button'; control.dataset.edge = side;
      control.addEventListener('click', () => pick(side)); switcher.append(control);
    }
    controls.append(switcher); card.append(controls);
    if (item.human) card.append(el('p', 'ap-why', item.human));   // the one plain sentence: why this needs a person
    if (item.reason) card.append(el('p', 'ap-reason lu-muted', item.reason));
    if (item.agreement?.length) card.append(el('p', 'lu-cap lu-muted', 'Agree: ' + item.agreement.join(', ')));
    if (item.dissent?.length) card.append(el('p', 'lu-cap lu-muted', 'Different timing: ' + item.dissent.join(', ')));
    const note = el('p', 'lu-cap lu-muted ap-plex');
    note.append(icon('info-circle'), plexNote(item));
    card.append(note);
    if (removable(item)) {   // the one plain line that says what "Remove Plex’s skip" would do
      const remove = el('p', 'lu-cap lu-muted ap-plex ap-remove-note');
      remove.append(icon('x-circle'), removeSentence(item));
      card.append(remove);
    }

    const tray = el('div', 'lu-tray ap-choose');
    tray.setAttribute('role', 'group'); tray.setAttribute('aria-label', 'Your choice');
    tray.append(trayRow(rv, item, fix));

    reviewEl.replaceChildren(top, bar, help, card, tray);
    keepClearOfTray(rv, tray);

    const make = (side, edge, originalMs, label) => Clip.create(boxes[side], {
      side, mediaId: item.media_version_id, durationMs: item.duration_ms, edgeMs: edge, originalMs, label,
      controls, onChange: () => { fit(); paintTimes(); },
    });
    rv.clips = { start: make('start', startOf(item), item.start_ms, 'Skip starts'), end: make('end', endOf(item), item.end_ms, 'Skip ends') };
    fit();
    pick(rv.active);
    paintTimes();
    if (rv.adjusting) for (const clip of Object.values(rv.clips)) clip.edit(true);
    heading.focus({ preventScroll: true });
    const next = rv.items[rv.index + 1];
    if (next) {
      Clip.prefetch(next.media_version_id, startOf(next)); Clip.prefetch(next.media_version_id, endOf(next));
      // After this skip's own videos had a head start, have the server make the next skip's ready.
      clearTimeout(rv.warmTimer);
      rv.warmTimer = setTimeout(() => {
        if (state.review !== rv || rv.items[rv.index + 1] !== next) return;
        Clip.warm(next.media_version_id, startOf(next), 'start'); Clip.warm(next.media_version_id, endOf(next), 'end');
      }, 2500);
    }
  }

  const edgeTitle = (item, side, ms) => {
    const fix = item.type === 'correction';
    if (side === 'start') return fix ? 'Proposed start' : 'Skip starts here';
    if (ms === item.duration_ms) return fix ? 'Proposed end: the episode ends' : 'Episode ends here';
    return fix ? 'Proposed end' : 'Playback resumes here';
  };

  /* What the owner approved at one edge of a correction, as a still beside the proposed edge. */
  function approvedStill(item, side) {
    const at = item.approved[side === 'start' ? 'start_ms' : 'end_ms'], same = Math.abs(at - (side === 'start' ? item.start_ms : item.end_ms)) < 1000;
    const figure = el('figure', 'ap-was');
    const img = el('img'); img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
    img.src = Clip.frameUrl(item.media_version_id, at);
    img.addEventListener('error', () => img.classList.add('is-missing'), { once: true });
    const caption = el('figcaption', 'lu-cap lu-muted');
    caption.append('Approved now · ', el('b', 'lu-num', fmt(at)), same ? ' · about the same' : '');
    figure.append(img, caption);
    return figure;
  }

  /* The start can't pass the end, nor the end the start: each clip learns the other's limit. */
  function fit() {
    const rv = state.review;
    if (!rv || !rv.clips) return;
    const item = rv.items[rv.index];
    rv.clips.start.bounds(0, rv.clips.end.edge - 1);
    rv.clips.end.bounds(rv.clips.start.edge + 1, item.duration_ms);
  }
  function pick(side) {
    const rv = state.review;
    if (!rv) return;
    rv.active = side;
    for (const box of reviewEl.querySelectorAll('.ap-edge')) box.classList.toggle('is-active', box.dataset.side === side);
    for (const side of ['start', 'end']) {
      rv.clips[side].select(side === rv.active);
      reviewEl.querySelector('[data-edge="' + side + '"]').setAttribute('aria-pressed', String(side === rv.active));
    }
  }
  function paintTimes() {
    const rv = state.review, node = $('apTimes');
    if (!rv || !rv.clips || !node) return;
    const item = rv.items[rv.index], start = rv.clips.start.edge, end = rv.clips.end.edge;
    node.replaceChildren();
    const one = (ms, moved) => el('span', moved ? 'lu-acc' : null, fmt(ms));
    node.append(one(start, start !== item.start_ms), ' → ', one(end, end !== item.end_ms), ' · ' + length(end - start));
    reviewEl.querySelector('[data-side="end"] .ap-edge-title').textContent = edgeTitle(item, 'end', end);
  }

  function setAdjusting(on) {
    const rv = state.review;
    if (!rv || rv.busy || !rv.clips) return;
    rv.adjusting = on;
    for (const clip of Object.values(rv.clips)) clip.edit(on);
    if (!on) for (const clip of Object.values(rv.clips)) clip.pause();
    const adjust = reviewEl.querySelector('[data-act="adjust"]');
    if (adjust) adjust.setAttribute('aria-pressed', String(on));
    const card = reviewEl.querySelector('.ap-card');
    if (card) card.dataset.adjusting = String(on);
  }

  async function decide(choice) {
    const rv = state.review;
    if (!rv || rv.busy || rv.index >= rv.items.length || !rv.clips) return;
    const item = rv.items[rv.index], start = rv.clips.start.edge, end = rv.clips.end.edge;
    // A correction is answered the same two ways: approve it (replacing the approval) or keep the approval.
    if (item.redetected && choice !== 'keep') return;   // Plex’s own skip: there is nothing of Reprise’s to approve
    const decision = item.type === 'correction' ? (choice === 'skip' ? 'correct' : 'keep_approval') : item.redetected ? 'accept_plex_skip' : choice;
    const body = {
      media_version_id: item.media_version_id, expected_revision: rv.revs.get(item.media_version_id), kind: item.kind, decision,
    };
    if (decision === 'skip' || decision === 'correct') Object.assign(body, { start_ms: start, end_ms: end });
    if (decision === 'accept_plex_skip') Object.assign(body, { start_ms: item.start_ms, end_ms: item.end_ms });
    rv.busy = true;
    reviewEl.classList.add('is-busy');
    try {
      const answer = await api('/approvals/decide', body);
      if (state.review !== rv) return;
      rv.revs.set(item.media_version_id, answer.revision);
      item.edit = { start_ms: start, end_ms: end };
      rv.history.push({ index: rv.index, item, decision, undo: answer.undo });
      rv.index += 1;
      rv.adjusting = location.hash === '#fix';
      rv.active = 'start';
      toast({
        skip: 'Skip approved. Nothing sent to Plex.',
        correct: 'Correction approved. It replaces your earlier approval. Nothing sent to Plex.',
        keep_approval: 'Kept your approval. Nothing changed.',
        accept_plex_skip: 'Kept Plex’s skip. You won’t be asked again.',
      }[decision] || 'Suggestion dismissed. Plex unchanged.',
        { undo: () => { if (state.review === rv) undoLast(); } });
      renderReview();
    } catch (error) {
      if (state.review !== rv) return;
      if (error.status === 409) {
        toast(error.message + ' Reloading this review.', { tone: 'bad' });
        loadRoute();
        return;
      }
      toast(error.message, { tone: 'bad' });
    } finally {
      if (state.review === rv) { rv.busy = false; reviewEl.classList.remove('is-busy'); }
    }
  }

  /* The rest of the season follows the pattern once two skips of this kind were approved exactly as suggested and
   * every remaining one has the same source and the same length (to 1.5 s). One changed or kept skip ends the offer. */
  function matching(rv) {
    const item = rv.items[rv.index], len = i => i.end_ms - i.start_ms;
    if (item.type === 'correction') return null;
    const done = rv.history.filter(h => h.item.kind === item.kind);
    const clean = done.filter(h => h.decision === 'skip' && h.item.edit.start_ms === h.item.start_ms && h.item.edit.end_ms === h.item.end_ms);
    if (clean.length < 2 || clean.length !== done.length) return null;
    const lengths = clean.map(h => len(h.item)).sort((a, b) => a - b), usual = lengths[lengths.length >> 1];
    const fits = i => i.type !== 'correction' && i.kind === item.kind && i.source === item.source && !i.dissent?.length && Math.abs(len(i) - usual) <= 1500;
    if (!clean.every(h => fits(h.item))) return null;
    const rest = rv.items.slice(rv.index).filter(fits);
    return rest.length > 1 && rest.includes(item) ? { rest, usual, approved: clean.length } : null;
  }

  function batchPanel(item, batch) {
    const kind = KIND[item.kind].toLowerCase(), many = kind === 'credits' ? 'credits skips' : kind + 's';
    const panel = el('section', 'ap-batch');
    panel.append(el('h3', 'lu-h', plural(batch.rest.length, 'more ' + kind + ' skip') + ' match the ' + batch.approved + ' you approved'));
    panel.append(el('p', 'lu-cap lu-muted', 'Same source and same length (' + fmt(batch.usual) + ').'));
    const list = el('ul', 'ap-batch-list');
    for (const other of batch.rest) {
      const row = el('li');
      row.append(el('span', 'lu-cap', other.label));
      for (const at of [other.start_ms, other.end_ms]) {
        const img = el('img'); img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
        img.src = Clip.frameUrl(other.media_version_id, at);
        img.addEventListener('error', () => img.classList.add('is-missing'), { once: true });
        row.append(img);
      }
      row.append(el('span', 'lu-cap lu-muted lu-num', fmt(other.start_ms, true) + ' to ' + fmt(other.end_ms, true)));
      list.append(row);
    }
    const approve = el('button', 'lu-btn', 'Approve all ' + batch.rest.length + ' matching ' + many);
    approve.type = 'button'; approve.dataset.act = 'batch';
    approve.addEventListener('click', () => approveMatching(batch.rest));
    const sheet = el('details', 'ap-batch-sheet');
    sheet.append(el('summary', null, 'Compare them at a glance'),
      el('p', 'lu-cap lu-muted', 'Left: where the skip starts. Right: where playback resumes.'), list);
    panel.append(approve, sheet);
    return panel;
  }

  /* Approve each matching skip as suggested: the same request, revision check and Undo as one-by-one, nothing sent to Plex. */
  async function approveMatching(rest) {
    const rv = state.review;
    if (!rv || rv.busy) return;
    const picked = new Set(rest), later = rv.items.slice(rv.index).filter(i => !picked.has(i));
    rv.items.splice(rv.index, rv.items.length - rv.index, ...rest, ...later);
    rv.busy = true;
    reviewEl.classList.add('is-busy');
    let done = 0, problem = null;
    try {
      for (const item of rest) {
        const answer = await api('/approvals/decide', {
          media_version_id: item.media_version_id, expected_revision: rv.revs.get(item.media_version_id), kind: item.kind,
          decision: 'skip', start_ms: item.start_ms, end_ms: item.end_ms,
        });
        if (state.review !== rv) return;
        rv.revs.set(item.media_version_id, answer.revision);
        item.edit = { start_ms: item.start_ms, end_ms: item.end_ms };
        rv.history.push({ index: rv.index, item, decision: 'skip', undo: answer.undo });
        rv.index += 1; done += 1;
      }
    } catch (error) {
      problem = error;
    } finally {
      if (state.review === rv) { rv.busy = false; reviewEl.classList.remove('is-busy'); }
    }
    if (state.review !== rv) return;
    rv.active = 'start';
    const undo = () => { if (state.review === rv) undoMany(done); };
    if (!problem) toast(plural(done, 'skip') + ' approved. Nothing sent to Plex.', { undo, ms: 12000 });
    else toast((done ? plural(done, 'skip') + ' approved, then it stopped. ' : '') + problem.message, { tone: 'bad', undo: done ? undo : null });
    if (problem?.status === 409) loadRoute(); else renderReview();
  }

  async function undoMany(count) {
    const rv = state.review;
    for (let i = 0; i < count && state.review === rv && rv.history.length; i += 1) {
      const before = rv.history.length;
      await undoLast();
      if (state.review !== rv || rv.history.length === before) return;
    }
  }

  async function undoLast() {
    const rv = state.review;
    if (!rv || rv.busy || !rv.history.length) return;
    const last = rv.history[rv.history.length - 1], id = last.item.media_version_id;
    rv.busy = true;
    reviewEl.classList.add('is-busy');
    try {
      const answer = await api('/approvals/decide', { media_version_id: id, expected_revision: rv.revs.get(id), ...last.undo });
      if (state.review !== rv) return;
      rv.revs.set(id, answer.revision);
      rv.history.pop();
      if (last.decision === 'remove') {   // the Recent changes row for it says so too
        const row = state.sent.find(entry => entry.result.removed && entry.result.sent[0]?.change_id === last.undo.change_id);
        if (row) { row.undone = { restored: [{ media_version_id: id, label: last.item.label, withdrawn: false }], failed: [] }; renderSent(); }
      }
      rv.index = last.index;
      const moved = Boolean(last.item.edit && (last.item.edit.start_ms !== last.item.start_ms || last.item.edit.end_ms !== last.item.end_ms));
      rv.adjusting = moved || location.hash === '#fix';
      if (!moved) last.item.edit = null;
      toast('Undone. Choose again.', { ms: 3500 });
      renderReview();
    } catch (error) {
      toast(error.message, { tone: 'bad' });
    } finally {
      if (state.review === rv) { rv.busy = false; reviewEl.classList.remove('is-busy'); }
    }
  }

  function renderDone() {
    const rv = state.review;
    teardownClips();
    const approved = rv.history.filter(h => h.decision === 'skip' || h.decision === 'correct').length;
    const kept = rv.history.filter(h => h.decision === 'keep_approval').length;
    const removed = rv.history.filter(h => h.decision === 'remove').length;
    const dismissed = rv.history.length - approved - kept - removed;
    const text = el('div', 'lu-col');
    const heading = el('h2', 'lu-title', rv.episode ? 'Episode review complete' : 'Timing review complete');
    heading.tabIndex = -1;
    text.append(heading, el('p', 'lu-muted', [
      approved ? plural(approved, 'skip') + ' approved' : '',
      kept ? plural(kept, 'approval') + ' kept' : '',
      dismissed ? plural(dismissed, 'suggestion') + ' dismissed' : '',
      removed ? plural(removed, 'Plex skip') + ' removed' : '',
    ].filter(Boolean).join(' · ')), el('p', 'lu-cap lu-muted', removed
      ? 'Plex was backed up first. Each removal is in Recent changes, with Undo.' : 'Nothing was sent to Plex.'));
    const box = el('div', 'lu-panel ap-done');
    const actions = el('div', 'ap-done-actions');
    const back = backToSeason(rv);
    back.classList.add('lu-primary');
    back.dataset.act = 'back';
    const undo = button('Undo the last choice', { icon: 'arrow-counterclockwise', act: 'undo' });
    actions.append(back, undo);
    box.append(glyph('check2-all', 'lu-pos', 'lu-big'), text, actions);
    reviewEl.replaceChildren(box);
    heading.focus({ preventScroll: true });
  }

  /* ── clicks and keys in the review ────────────────────────────────────────────────────────────────────────── */
  reviewEl.addEventListener('click', event => {
    const target = event.target.closest('[data-act]');
    if (!target || target.disabled) return;
    const rv = state.review;
    switch (target.dataset.act) {
      case 'back': break; // the link handles the browser history
      case 'skip': decide('skip'); break;
      case 'keep': decide('keep'); break;
      case 'remove': showConfirm(true); break;
      case 'remove-no': showConfirm(false); break;
      case 'remove-yes': removePlexSkip(); break;
      case 'adjust': if (rv) setAdjusting(!rv.adjusting); break;
      case 'undo': undoLast(); break;
      case 'keys': {
        const panel = $('apKeys');
        if (!panel) break;
        panel.hidden = !panel.hidden;
        target.setAttribute('aria-expanded', String(!panel.hidden));
        break;
      }
      default: break;
    }
  });

  document.addEventListener('keydown', event => {
    const rv = state.review;
    if (!rv || rv.busy || root.dataset.view !== 'review' || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const from = event.target;
    if (from.closest && from.closest('input, textarea, select, video, dialog, [contenteditable], .lu-thm-pop')) return;
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    const finished = rv.index >= rv.items.length;
    if (rv.confirming && key !== 'Escape' && key !== 'r') return;   // while Plex’s skip is being asked about, nothing else answers
    if (key === 'Escape') {
      const panel = $('apKeys');
      if (rv.confirming) showConfirm(false);
      else if (panel && !panel.hidden) {
        panel.hidden = true;
        const toggle = reviewEl.querySelector('[data-act="keys"]');
        toggle.setAttribute('aria-expanded', 'false');
        toggle.focus();
      } else reviewEl.querySelector('[data-act="back"]')?.click();
    } else if (key === 'u') {
      if (event.repeat) return;
      undoLast();
    } else if (finished) {
      return;
    } else if (key === 's' || key === 'k') {
      if (event.repeat) return;   // a held key must never approve several in a row
      decide(key === 's' ? 'skip' : 'keep');
    } else if (key === 'r') {
      if (event.repeat) return;   // a held key must never confirm what the first press asked
      if (rv.confirming) removePlexSkip(); else showConfirm(true);
    } else if (key === 'm') {
      if (event.repeat) return;
      reviewEl.querySelector('[data-act="batch"]')?.click();
    } else if (key === 'a') {
      if (event.repeat) return;
      setAdjusting(!rv.adjusting);
    } else if (key === ' ') {
      if (from.closest && from.closest('button, a, summary')) return;
      rv.clips?.[rv.active].toggle();
    } else if (key === '1' || key === '2') {
      pick(key === '1' ? 'start' : 'end');
    } else if ((key === 'ArrowLeft' || key === 'ArrowRight') && rv.clips) {
      rv.clips[rv.active].nudge((key === 'ArrowLeft' ? -1 : 1) * (event.shiftKey ? 2000 : 500));
    } else if (key === 'c' && rv.clips) {
      rv.clips[rv.active].snap();
    } else if (key === '?') {
      const toggle = reviewEl.querySelector('[data-act="keys"]');
      if (toggle) toggle.click();
    } else return;
    event.preventDefault();
  });

  /* ═══ Start ═══════════════════════════════════════════════════════════════════════════════════════════════════ */
  loadRoute();
  if (location.hash !== '#automatic-sends') loadAutomatic();
  loadAccuracy();
})();
