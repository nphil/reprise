/* Sharing page: the Plex publication switch and the API clients (apps such as Marquee) that read saved results. */
(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const state = { secret: false };
    let messageTimer = null, firstLoaded = false, firstSaving = false;
    const el = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
    const SCOPE_WORDS = { 'results:read': 'Read results', 'jobs:read': 'See job status', 'analysis:request': 'Ask for analysis' };
    // The in-app dialog (base.html) looks like the rest of Reprise; a native prompt is only the fallback.
    const ask = (text, options) => (window.appConfirm ? window.appConfirm(text, options) : Promise.resolve(window.confirm(text)));
    const button = (text, fn, cls = 'rp-btn') => { const b = el('button', text, cls); b.type = 'button'; b.addEventListener('click', fn); return b; };
    function message(text, error = false) {
        const n = $('rpMessage'); clearTimeout(messageTimer); n.textContent = text; n.classList.toggle('error', error); n.hidden = !text;
        if (text && !error) messageTimer = setTimeout(() => { n.hidden = true; }, 9000);
    }
    async function api(path, options = {}) {
        const init = { ...options, headers: { ...(options.headers || {}) } };
        if (init.body && typeof init.body !== 'string') { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(init.body); }
        const response = await fetch(path, init);
        if (response.status === 204) return {};
        let data; try { data = await response.json(); } catch (_) { throw new Error(`Request failed (${response.status}).`); }
        if (!response.ok) throw new Error(data.error || data.message || `Request failed (${response.status}).`);
        return data;
    }
    const fail = error => message((error && error.message) || 'Something went wrong.', true);

    function showSettings(settings) {
        $('rpWritesEnabled').checked = !!settings.writes_enabled; $('rpWritesEnabled').disabled = !settings.publication_available;
        const note = $('rpWriteState');
        note.textContent = settings.publication_available
            ? (settings.writes_enabled ? 'Sending to Plex is on. You still confirm each change yourself.' : "Sending to Plex is off. Reprise can't change anything in Plex.")
            : "Sending to Plex isn't available yet. Connect Plex first, in Connections.";
        if (!settings.publication_available) { const link = el('a', 'Open Connections'); link.href = '/servers'; note.append(link); }
        showAutopilot(settings.autopilot);
        window.dispatchEvent(new CustomEvent('rp:settings', { detail: settings }));
    }
    $('rpWritesEnabled').addEventListener('change', async event => {
        const enabled = event.target.checked;
        if (enabled && !await ask("Reprise will be able to send the changes you've reviewed to Plex. Nothing is sent yet. You still confirm each change.", { title: 'Allow sending to Plex?', confirmText: 'Allow', variant: 'warning' })) { event.target.checked = false; return; }
        event.target.disabled = true;
        try { showSettings(await api('/api/reprise/settings', { method: 'PATCH', body: { writes_enabled: enabled } })); }
        catch (error) {
            fail(error);
            try { showSettings(await api('/api/reprise/settings')); } catch (reloadError) { $('rpWriteState').textContent = reloadError.message; return; }
            $('rpWriteState').textContent = error.message;
        }
    });

    // Automatic work: the switches of the background job and a line about what it is doing. The panel stays hidden when Reprise has no such job.
    // The intro switch only exists while the server offers it (its setting is then in the answer).
    const AUTO_SWITCHES = { rpAutoSend: 'auto_send', rpAutoSendEndings: 'auto_send_endings', rpBackfill: 'backfill', rpPauseWatching: 'pause_while_watching', rpAlerts: 'alerts' };
    const AUTO_CHOICES = { rpPauseMode: 'pause_mode', rpPauseMinutes: 'pause_resume_minutes' };
    function ago(iso) {
        const then = Date.parse(iso);
        if (!iso || Number.isNaN(then)) return null;
        const seconds = Math.max(0, Math.round((Date.now() - then) / 1000));
        if (seconds < 60) return 'just now';
        const [size, name] = [[86400, 'day'], [3600, 'hour'], [60, 'minute']].find(([unit]) => seconds >= unit);
        const count = Math.floor(seconds / size);
        return `${count} ${name}${count === 1 ? '' : 's'} ago`;
    }
    function introSwitch(offered) {
        const slot = $('rpAutoIntroSlot'), existing = $('rpAutoSendIntros');
        if (!offered) { slot.replaceChildren(); return; }
        if (existing) return;
        const row = el('div', null, 'rp-auto-row'), wrap = el('div', null, 'form-check form-switch rp-switch');
        const box = el('input', null, 'form-check-input');
        box.id = 'rpAutoSendIntros'; box.type = 'checkbox'; box.setAttribute('role', 'switch'); box.setAttribute('aria-describedby', 'rpAutoSendIntrosHelp');
        const label = el('label', 'Send the sure intros to Plex automatically', 'form-check-label'); label.htmlFor = box.id;
        const help = el('p', 'When the AI model is sure where an intro starts and ends, or several of the file’s chapters, the online lists, the AI model and the comparison with other episodes agree, Reprise sends that skip to Plex on its own. Turn on “Allow sending to Plex” above first. It only does this for episodes, never films, and never over anything you set or protected. You can undo every automatic change.', 'rp-note');
        help.id = 'rpAutoSendIntrosHelp';
        wrap.append(box, label); row.append(wrap, help); slot.append(row);
        bindSwitch(box, 'auto_send_intros');
    }
    function showAutopilot(autopilot) {
        $('rpAutoPanel').hidden = !autopilot;
        if (!autopilot) return;
        introSwitch('auto_send_intros' in autopilot);
        if (!firstLoaded) { firstLoaded = true; loadFirst(); }
        for (const [id, key] of Object.entries({ ...AUTO_SWITCHES, rpAutoSendIntros: 'auto_send_intros' })) if ($(id)) $(id).checked = !!autopilot[key];
        $('rpPauseMode').value = autopilot.pause_mode || 'any';
        const minutes = String(autopilot.pause_resume_minutes ?? 2), minutesBox = $('rpPauseMinutes');
        if (![...minutesBox.options].some(option => option.value === minutes)) minutesBox.add(new Option(`${minutes} minutes`, minutes));
        minutesBox.value = minutes;
        const status = autopilot.status || {};
        const watching = status.playback || {}, watchNote = $('rpPauseWatchingNote');
        watchNote.textContent = watching.message || ''; watchNote.hidden = !watching.message;
        const blocked = $('rpAutoSendNote');
        blocked.textContent = status.auto_send_blocked || ''; blocked.hidden = !status.auto_send_blocked;
        const last = status.last_alert;
        const lastWhen = last && ago(last.at);
        $('rpAutoStatus').textContent = `${status.queue_length || 0} waiting in the queue · Last check for new files: ${ago(status.last_reconcile) || 'not yet'} · Last alert: ${last ? [last.title, lastWhen].filter(Boolean).join(', ') : 'none yet'}`;
    }
    // "Analyse these shows first": one tick per show that still has files to analyse. A tick saves the whole list at once.
    async function loadFirst() {
        const list = $('rpFirstList'), note = $('rpFirstState');
        try {
            const { shows } = await api('/api/reprise/analyse-first');
            list.replaceChildren();
            for (const show of shows) {
                const id = `rpFirst${show.show_key}`, row = el('div', null, 'form-check rp-first-row');
                const box = el('input', null, 'form-check-input'); box.type = 'checkbox'; box.id = id; box.value = show.show_key;
                box.checked = show.chosen || show.anime; box.disabled = show.anime && !show.chosen; box.dataset.animeOnly = box.disabled ? '1' : '';
                const label = el('label', null, 'form-check-label'); label.htmlFor = id;
                label.append(el('span', show.title), el('span', ` · ${show.remaining} ${show.remaining === 1 ? 'episode' : 'episodes'} left${show.anime ? ' · Anime' : ''}`, 'rp-note'));
                row.append(box, label); list.append(row);
                box.addEventListener('change', saveFirst);
            }
            note.textContent = shows.length ? '' : 'Every show has been analysed.';
        } catch (error) { note.textContent = error.message; }
    }
    async function saveFirst() {
        if (firstSaving) return;
        firstSaving = true;
        const boxes = [...$('rpFirstList').querySelectorAll('input')];
        boxes.forEach(box => { box.disabled = true; });
        try {
            const chosen = boxes.filter(box => box.checked && !box.dataset.animeOnly).map(box => box.value);
            showSettings(await api('/api/reprise/settings', { method: 'PATCH', body: { analyse_first_shows: chosen } }));
            await loadFirst();
            $('rpFirstState').textContent = chosen.length ? `${chosen.length} chosen. The next batch starts with them.` : 'None chosen.';
        } catch (error) { fail(error); await loadFirst(); }
        firstSaving = false;
    }
    function bindSwitch(box, key) {
        box.addEventListener('change', async event => {
            const wanted = box.checked;
            box.disabled = true;
            try { showSettings(await api('/api/reprise/settings', { method: 'PATCH', body: { [key]: wanted } })); }
            catch (error) {
                box.checked = !wanted; fail(error);
                try { showSettings(await api('/api/reprise/settings')); } catch (_) { /* the switch already went back to what it was */ }
            } finally { box.disabled = false; }
        });
    }
    for (const [id, key] of Object.entries(AUTO_SWITCHES)) bindSwitch($(id), key);
    for (const [id, key] of Object.entries(AUTO_CHOICES)) {
        const box = $(id);
        box.addEventListener('change', async () => {
            box.disabled = true;
            try { showSettings(await api('/api/reprise/settings', { method: 'PATCH', body: { [key]: key === 'pause_mode' ? box.value : Number(box.value) } })); }
            catch (error) {
                fail(error);
                try { showSettings(await api('/api/reprise/settings')); } catch (_) { /* the choice already went back to what it was */ }
            } finally { box.disabled = false; }
        });
    }
    $('rpTestAlert').addEventListener('click', async event => {
        const send = event.currentTarget, result = $('rpAlertResult');
        send.disabled = true; result.textContent = 'Sending a test alert…';
        try {
            result.textContent = (await api('/api/reprise/alerts/test', { method: 'POST' })).message || 'The test alert was sent.';
            try { showSettings(await api('/api/reprise/settings')); } catch (_) { /* the status line just keeps its old numbers */ }
        } catch (error) { result.textContent = (error && error.message) || 'The test alert could not be sent.'; }
        finally { send.disabled = false; }
    });

    function showSecret(result) {
        if (!result.secret) throw new Error('The server did not return the new key.');
        $('rpSecretValue').textContent = result.secret; $('rpSecret').hidden = false; state.secret = true; $('rpClientOpen').disabled = true;
    }
    async function loadClients() {
        const root = $('rpClients');
        try {
            const data = await api('/api/reprise/clients'), clients = Array.isArray(data) ? data : data.clients;
            if (!Array.isArray(clients)) throw new Error('The apps response was incomplete.');
            root.replaceChildren(); root.className = '';
            if (!clients.length) { root.className = 'rp-state'; root.textContent = 'No apps have access yet.'; return; }
            clients.forEach(client => {
                const row = el('div', null, 'rp-client'), info = el('div');
                info.append(el('strong', client.name), document.createElement('br'), el('span', (client.scopes || []).map(scope => SCOPE_WORDS[scope] || scope).join(', ') + (client.revoked ? ' · Revoked' : ''), 'rp-note')); row.append(info);
                if (!client.revoked) {
                    row.append(button('Replace key', async () => {
                        if (!await ask("The old key for " + client.name + ' stops working straight away. Anything using it will need the new key.', { title: 'Replace key?', confirmText: 'Replace key', variant: 'warning' })) return;
                        try { showSecret(await api('/api/reprise/clients/' + encodeURIComponent(client.id) + '/rotate', { method: 'POST', body: {} })); await loadClients(); } catch (error) { fail(error); }
                    }));
                    row.append(button('Revoke', async () => {
                        if (!await ask(client.name + ' will no longer be able to read your results.', { title: 'Revoke access?', confirmText: 'Revoke' })) return;
                        try { await api('/api/reprise/clients/' + encodeURIComponent(client.id), { method: 'DELETE' }); await loadClients(); } catch (error) { fail(error); }
                    }, 'rp-btn danger'));
                }
                root.append(row);
            });
        } catch (error) { root.className = 'rp-state'; root.textContent = error.message; }
    }
    $('rpClients').addEventListener('click', event => {
        if (state.secret && event.target.closest('button')) { event.preventDefault(); event.stopImmediatePropagation(); message('Copy and close the current key first.', true); }
    }, true);
    $('rpClientOpen').addEventListener('click', () => { $('rpClientForm').hidden = false; $('rpClientForm').elements.name.focus(); });
    $('rpClientCancel').addEventListener('click', () => { $('rpClientForm').hidden = true; });
    $('rpClientForm').addEventListener('submit', async event => {
        event.preventDefault(); const form = event.currentTarget, scopes = ['results:read', 'jobs:read']; if (form.elements.analysis.checked) scopes.push('analysis:request');
        try { const result = await api('/api/reprise/clients', { method: 'POST', body: { name: form.elements.name.value.trim(), scopes } }); showSecret(result); form.reset(); form.hidden = true; await loadClients(); } catch (error) { fail(error); }
    });
    // The clipboard API only exists on https or localhost; on a plain-http address Reprise selects the key and uses the older copy command.
    async function copyKey() {
        const text = $('rpSecretValue').textContent;
        if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
        const range = document.createRange(); range.selectNodeContents($('rpSecretValue'));
        const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
        return document.execCommand('copy');
    }
    $('rpSecretCopy').addEventListener('click', async () => {
        try { message((await copyKey()) ? 'Key copied.' : 'The key is selected. Press Ctrl+C (or Cmd+C) to copy it.'); } catch (error) { fail(error); }
    });
    $('rpSecretClose').addEventListener('click', async () => {
        if (!await ask("It can't be shown again, so make sure you've copied it first.", { title: 'Hide this key?', confirmText: 'Hide key', variant: 'warning' })) return;
        $('rpSecret').hidden = true; $('rpSecretValue').textContent = ''; state.secret = false; $('rpClientOpen').disabled = false;
    });
    window.addEventListener('beforeunload', event => { if (state.secret) { event.preventDefault(); event.returnValue = ''; } });

    api('/api/reprise/settings').then(showSettings).catch(error => { $('rpWriteState').textContent = error.message; });
    loadClients();
})();
