/* Library page: browse episodes, analyze them, review what Reprise found. Publication switches and API clients live on
   the Sharing page (reprise-sharing.js). Every list/status shown here comes from /api/reprise/*. */
(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const state = {
        items: [], selected: new Set(), item: null, result: null, edits: [], cursor: null, request: 0, dirty: false,
        changes: [], libraries: null, settings: null, jobs: [], jobMedia: new Map(), seenJobs: new Map(), showOlder: false,
    };
    const activeRefreshes = new Set(), rangeViews = new WeakMap(), activityRows = new Map(), seasonLinks = new Map();
    let reviewRequest = 0, referenceRequest = 0, queueTimer = null, messageTimer = null, uid = 0;
    let jumpAttempt = 0, jumpTrigger = null;

    /* ── small helpers ─────────────────────────────────────────────────────────────────────────────────── */
    const terminalJob = status => ['completed', 'failed', 'cancelled'].includes(status);
    const el = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
    const button = (text, fn, cls = 'rp-btn') => { const b = el('button', text, cls); b.type = 'button'; b.addEventListener('click', fn); return b; };
    const clear = node => node.replaceChildren();
    const plural = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;
    const joinAnd = parts => { const list = parts.filter(Boolean); return list.length > 1 ? list.slice(0, -1).join(', ') + ' and ' + list[list.length - 1] : list[0] || ''; };
    /* A suggestion is a range someone else proposed (Plex or an online database) that Reprise did not confirm. */
    const isSuggestion = r => r.origin === 'plex' || r.origin === 'online';
    /* The owner's own exact skip (origin "owner"): their word stands in for the evidence, and it replaces every other skip of its type. */
    const isOwnerSpan = r => r.action === 'skip' && r.origin === 'owner';
    const ownedKinds = () => new Set(state.edits.filter(r => isOwnerSpan(r) && r.review_status === 'approved').map(r => r.kind));
    const isReplaced = r => r.action === 'skip' && !isOwnerSpan(r) && ownedKinds().has(r.kind);
    /* "Local model" is how the AI model's suggestions are stored; the owner reads "AI model". */
    const suggesters = r => (Array.isArray(r.suggested_by) && r.suggested_by.length ? r.suggested_by : ['Plex']).map(name => name === 'Local model' ? 'AI model' : name);
    const suggesterNames = ranges => [...new Set(ranges.flatMap(suggesters))];
    const suggestionBadge = r => suggesters(r).join(' + ') + ' suggestion';
    const option = (value, label) => { const n = el('option', label); n.value = value; return n; };
    const pad = n => String(n).padStart(2, '0');
    /* Exact time as m:ss.mmm (or h:mm:ss.mmm): the unit of every range, so it is what the editors show. */
    function ms(value) {
        const n = Math.max(0, Math.floor(Number(value) || 0)), h = Math.floor(n / 3600000), m = Math.floor(n / 60000) % 60, s = Math.floor(n / 1000) % 60;
        return `${h ? `${h}:` : ''}${h ? pad(m) : m}:${pad(s)}.${String(n % 1000).padStart(3, '0')}`;
    }
    const minutes = value => { const n = Number(value); return Number.isFinite(n) && n > 0 ? `${Math.max(1, Math.round(n / 60000))} min` : ''; };
    const seasonEpisode = item => item.season != null && item.episode != null ? `S${item.season} E${item.episode}` : '';
    const episodeName = item => item.title || 'Untitled episode';
    const longName = item => [item.show_title, seasonEpisode(item), episodeName(item)].filter(Boolean).join(' · ');
    const context = item => [item.show_title, seasonEpisode(item), minutes(item.duration_ms)].filter(Boolean).join(' · ');
    const kindLabel = kind => ({ intro: 'intro', credits: 'credits', recap: 'recap', preview: 'next-episode preview' }[kind] || kind || 'section');
    const decisionLabel = status => ({ approved: 'Approved', rejected: 'Rejected' }[status] || 'Needs review');
    const isCode = text => typeof text === 'string' && /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(text);
    /* A changed file is one status with several causes. The service says which (`stale`: label, message, next, action); a payload without it is the plain "file changed" case. */
    const LEGACY_STALE = { label: 'File changed', message: 'This file has changed since Reprise last read it.', next: 'Refresh the library so Reprise reads the new file, then analyze it again.', action: 'refresh' };
    const staleOf = x => (x && x.freshness === 'stale' ? x.stale || LEGACY_STALE : null);
    const needsRefresh = x => staleOf(x)?.action === 'refresh';

    function message(text, error = false) {
        const n = $('rpMessage'); clearTimeout(messageTimer);
        $('rpMessageText').textContent = text; n.classList.toggle('error', error); n.hidden = !text;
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

    /* Reasons arrive as sentences or as snake_case codes; show people the plain meaning and keep the raw text for Details. */
    const REASONS = [
        [/^unapproved_or_unverified$/, 'Nothing is approved yet, so nothing will be skipped.'],
        [/^Media analysis failed$/i, "Reprise couldn't read this file well enough to compare it."],
        [/^Media is unsupported$/i, "Reprise can't analyze this kind of file yet."],
        [/^Analysis cancelled$/i, 'The analysis was cancelled before it finished.'],
        [/^Analysis failed or media changed$/i, 'The analysis failed, or the file changed while it was running.'],
        [/^Analysis did not complete$/i, 'The analysis did not finish.'],
        [/^Binding changed; reanalysis required$/i, 'This file changed. Analyze it again.'],
        [/^Plex mapping or local media has changed or is unavailable$/i, "Reprise can't find this file where Plex says it is. Check that the media folder is still available, then refresh the library."],
        [/^Reference media is stale or unavailable$/i, 'An episode used for comparison has changed or is unavailable. Analyze again.'],
        [/^Reference unsupported/i, "Another episode couldn't be used for comparison because it uses a different video or audio format."],
        [/^No exact registered Plex playback identity$/i, "Reprise hasn't read this episode from Plex yet. Refresh the library."],
        [/^Playback identity is ambiguous$/i, "Plex lists this file more than once, so Reprise can't tell which copy to use."],
    ];
    function plainReason(reason) {
        const text = typeof reason === 'string' ? reason : (reason && (reason.message || reason.code)) || '';
        for (const [pattern, plain] of REASONS) if (pattern.test(text)) return plain;
        return isCode(text) ? 'Reprise needs attention here. Open Details for the technical reason.' : text;
    }
    const rawReasons = result => (result.reasons || []).filter(reason => reason !== 'unapproved_or_unverified');
    /* Evidence rows come from stored results, so analyses saved before the wording changed still show their old sentences; these show them in the current words. */
    const verdictLabel = verdict => ({ match: 'Match', unknown: 'No match' }[verdict] || verdict || 'No match');
    const EVIDENCE_TEXT = [
        [/^Recurrence of the canonical picture and sound/, 'Reprise found the same picture and sound in other episodes.'],
        [/^Content or timing could not be verified; preserve it\.?$/, "Reprise couldn't match this part with another episode, so it won't be skipped."],
        [/^Plex has a marker here, but comparing episodes did not confirm it\.?$/, "Plex has a marker here, but Reprise didn't find it in other episodes."],
    ];
    const plainEvidence = text => { const found = EVIDENCE_TEXT.find(([pattern]) => pattern.test(text || '')); return found ? found[1] : text || ''; };
    const CHANGE_STATUS = { prepared: 'Ready to send to Plex', applying: 'Sending to Plex…', applied: 'Sent to Plex', undoing: 'Undoing…', undone: 'Undone', uncertain: 'Not sure it went through', failed: 'Could not send', refused: 'Not sent' };

    /* ── status of an episode (list rows and review header) ─────────────────────────────────────────────── */
    function jobMediaIds(job) { return job.media_version_ids || state.jobMedia.get(job.id) || null; }
    function activeJobFor(id) {
        return state.jobs.find(job => job.operation === 'analysis' && !terminalJob(job.status) && (jobMediaIds(job) || []).includes(id)) || null;
    }
    function episodeStatus(item) {
        const job = activeJobFor(item.id);
        if (job) {
            const pct = typeof job.progress?.percent === 'number' && job.status === 'running' && (jobMediaIds(job) || []).length === 1 ? ` ${Math.round(job.progress.percent)}%` : ''; /* a job's percent belongs to the job, not to each episode in it */
            return { label: job.status === 'running' ? `Analyzing${pct}` : 'Waiting to analyze', tone: 'busy' };
        }
        const stale = staleOf(item); if (stale) return { label: stale.label, tone: 'warning' };
        switch (item.analysis_status) {
            case 'complete': {
                const r = item.ranges;
                if (r && typeof r === 'object') {
                    if (!(r.skip + r.keep)) return { label: 'Nothing found', tone: 'positive' };
                    if (!r.skip) return { label: 'Nothing to skip', tone: 'positive' };
                    const review = typeof r.to_review === 'number' ? r.to_review : r.proposed, suggested = r.suggested || 0;
                    const who = r.suggested_by, plexOnly = Array.isArray(who) && who.length === 1 && who[0] === 'Plex';
                    const shown = [review ? `${review} to review` : '', suggested ? plural(suggested, plexOnly ? 'Plex suggestion' : 'suggestion') : ''].filter(Boolean);
                    if (shown.length) return { label: shown.join(' · '), tone: 'accent' };
                    return { label: 'Reviewed', tone: 'positive' };
                }
                return { label: 'Analyzed', tone: 'positive' };
            }
            case 'running': return { label: 'Analyzing', tone: 'busy' };
            case 'failed': return { label: 'Analysis failed', tone: 'danger' };
            case 'cancelled': return { label: 'Cancelled', tone: 'warning' };
            case 'unsupported': return { label: 'Not supported', tone: 'warning' };
            default: return { label: 'Not analyzed', tone: null };
        }
    }
    function paintChip(chip, status) { chip.textContent = status.label; if (status.tone) chip.dataset.tone = status.tone; else delete chip.dataset.tone; }

    /* ── library list ───────────────────────────────────────────────────────────────────────────────────── */
    function selectOptions(select, values, all, name = String) {
        const previous = select.value; select.replaceChildren(option('', all));
        values.forEach(v => select.append(option(String(v), name(v))));
        if (values.some(v => String(v) === previous)) select.value = previous;
    }
    /* The scroller holds the rows and "Show more"; it is only on screen while it has something to show, so an empty or failed list takes no room. */
    function syncScroll() { $('rpScroll').hidden = !$('rpLibraryList').hasChildNodes(); }
    function showSkeleton() { const box = $('rpLibraryList'); clear(box); const s = el('div', null, 'rp-skeleton'); s.setAttribute('aria-hidden', 'true'); for (let i = 0; i < 6; i++) s.append(el('i')); box.append(s); syncScroll(); }
    function libraryQuery(extra = {}) {
        const q = new URLSearchParams({ limit: '100', ...extra });
        if ($('rpSearch').value.trim()) q.set('search', $('rpSearch').value.trim());
        if ($('rpShow').value) q.set('show', $('rpShow').value);
        if ($('rpSeason').value) q.set('season', $('rpSeason').value);
        return q;
    }
    /* The server's own rule (list_media): a show is a substring, a season is exact, a search looks in the title and the show. The page uses it to tell whether an episode belongs in the list the filters ask for. */
    function matchesFilters(item) {
        const search = $('rpSearch').value.trim().toLowerCase(), show = $('rpShow').value.toLowerCase(), season = $('rpSeason').value;
        if (show && !String(item.show_title || '').toLowerCase().includes(show)) return false;
        if (season && String(item.season) !== season) return false;
        return !search || `${item.title || ''} ${item.show_title || ''}`.toLowerCase().includes(search);
    }
    const clearFilters = () => { $('rpSearch').value = ''; $('rpShow').value = ''; $('rpSeason').value = ''; return loadLibrary(); };
    function applyFilters(result) {
        if (Array.isArray(result.shows)) selectOptions($('rpShow'), result.shows, 'All shows');
        if (Array.isArray(result.seasons)) selectOptions($('rpSeason'), result.seasons, 'All seasons', v => `Season ${v}`);
        syncReportLink();
    }
    /* "Plex report" opens the report for the show and season picked here. */
    function syncReportLink() {
        const a = $('rpReportLink'), q = new URLSearchParams();
        if ($('rpShow').value) q.set('show', $('rpShow').value);
        if ($('rpShow').value && $('rpSeason').value) q.set('season', $('rpSeason').value);
        a.href = a.pathname + (q.size ? '?' + q : '');
    }
    const reviewSeasonUrl = (show, season) => '/reprise/approve?' + new URLSearchParams({ show, season });
    async function loadLibrary(append = false) {
        const seq = ++state.request;
        if (!append) {
            showSkeleton(); seasonLinks.clear();
            const status = $('rpLibraryState'); status.textContent = 'Loading library…'; status.hidden = false;
            $('rpMore').hidden = true; $('rpSeasonTools').hidden = true; $('rpSelectAll').hidden = true;
        }
        try {
            const q = libraryQuery(); if (append && state.cursor) q.set('cursor', state.cursor);
            const result = await api('/api/reprise/media?' + q); if (seq !== state.request) return;
            if (!Array.isArray(result.items)) throw new Error('The library response was incomplete.');
            state.items = append ? state.items.concat(result.items) : result.items; state.cursor = result.next_cursor || null;
            applyFilters(result); renderLibrary(); renderReferences(); if (!append) reconcileOpenEpisode();
        } catch (error) { if (seq === state.request) renderLibraryError(error); }
    }
    /* After a job finishes, re-read the pages already on screen so every status is current without losing the user's place. */
    async function reloadLoaded() {
        const seq = ++state.request, want = Math.max(100, state.items.length), box = $('rpScroll'), scroll = box.scrollTop;
        try {
            let items = [], cursor = null, last = null;
            do {
                const q = libraryQuery(); if (cursor) q.set('cursor', cursor);
                last = await api('/api/reprise/media?' + q); if (seq !== state.request) return;
                items = items.concat(last.items || []); cursor = last.next_cursor || null;
            } while (cursor && items.length < want);
            state.items = items; state.cursor = cursor; applyFilters(last);
            if (state.item) state.item = items.find(i => i.id === state.item.id) || state.item;
            renderLibrary(); box.scrollTop = scroll;
        } catch (_) { /* the next poll tries again */ }
    }
    function renderLibraryError(error) {
        const box = $('rpLibraryState'); clear($('rpLibraryList')); syncScroll(); box.hidden = false; box.replaceChildren(el('span', error.message || 'The library could not be loaded.'), document.createElement('br'), button('Try again', () => loadLibrary()));
        $('rpMore').hidden = true; $('rpSelectAll').hidden = true; $('rpSeasonTools').hidden = true;
    }
    function renderEmpty(filtered) {
        const box = $('rpLibraryState'); clear(box); box.hidden = false;
        if (filtered) { box.append(el('span', 'No episodes match these filters.'), document.createElement('br'), button('Clear filters', clearFilters)); return; }
        box.append(el('strong', 'No episodes yet'), document.createElement('br'), el('span', 'Reprise lists episodes after it reads them from Plex.'));
        const slot = el('div');
        const offer = libs => {
            const actions = el('div', null, 'rp-actions');
            if (libs.length) actions.append(button('Refresh library', startRefresh, 'rp-btn primary'));
            else { slot.append(el('p', 'No Plex library is connected yet.', 'rp-note')); const a = el('a', 'Open Connections', 'rp-btn primary'); a.href = '/servers'; actions.append(a); }
            /* The guide lists what is still to do, so a first-time owner with an empty list is one click from the next step. */
            const guide = el('a', 'Setup guide', 'rp-btn quiet'); guide.href = '/setup-guide'; actions.append(guide);
            slot.append(actions);
        };
        box.append(slot);
        loadLibraries().then(offer, () => offer([{}]));
    }
    function refreshSeasonLinks() {
        for (const { items, link } of seasonLinks.values()) {
            // This is a signpost, not the queue count: Review checks what Plex already has.
            link.hidden = !items.some(item => item.freshness === 'current' && (item.ranges?.to_review || item.ranges?.suggested || item.ranges?.approved || item.confident));
        }
    }
    function renderLibrary() {
        const target = $('rpLibraryList'), fragment = document.createDocumentFragment();
        const filtered = !!($('rpSearch').value.trim() || $('rpShow').value || $('rpSeason').value);
        const groups = new Map(); seasonLinks.clear();
        $('rpLibraryState').hidden = state.items.length > 0;
        if (!state.items.length) renderEmpty(filtered);
        for (const item of state.items) {
            const key = JSON.stringify([item.show_title || '', item.season ?? null]);
            let group = groups.get(key);
            if (!group) {
                const section = el('section', null, 'rp-season'), head = el('div', null, 'rp-season-head');
                const heading = item.show_title ? [item.show_title, item.season != null && `Season ${item.season}`].filter(Boolean).join(' · ') : 'Movies and specials';
                const title = el('div', null, 'rp-season-heading');
                title.append(el('h3', heading)); head.append(title);
                group = { title, rows: el('div', null, 'rp-season-episodes'), items: [] }; groups.set(key, group);
                if (item.show_title && item.season != null) {
                    const link = el('a', 'Review season', 'rp-btn rp-season-review');
                    link.href = reviewSeasonUrl(item.show_title, item.season);
                    const icon = el('i', null, 'bi bi-chevron-right'); icon.setAttribute('aria-hidden', 'true'); link.append(icon);
                    link.setAttribute('aria-label', `Review season ${item.season} of ${item.show_title}`);
                    head.append(link); seasonLinks.set(key, { items: group.items, link });
                }
                section.append(head, group.rows); fragment.append(section);
            }
            if (!group.poster && item.poster_url) {
                const poster = window.RepriseArtwork?.seasonPoster(item.poster_url);
                if (poster) {
                    group.poster = el('span', null, 'rp-season-artwork');
                    group.poster.append(poster); group.title.prepend(group.poster);
                }
            }
            group.items.push(item);
            const row = el('div', null, 'rp-episode'), label = el('label');
            const check = el('input'); check.type = 'checkbox'; check.checked = state.selected.has(item.id); check.disabled = !canSelect(item);
            check.dataset.mediaId = item.id; check.setAttribute('aria-label', `Select ${longName(item)} for analysis`);
            check.addEventListener('change', () => { check.checked ? state.selected.add(item.id) : state.selected.delete(item.id); renderSelection(); });
            const open = button('', () => openItem(item), 'rp-episode-open'); open.dataset.mediaId = item.id;
            if (state.item?.id === item.id) open.setAttribute('aria-current', 'true');
            const metadata = el('span', null, 'rp-episode-meta');
            const shortContext = [item.episode != null && `E${item.episode}`, minutes(item.duration_ms)].filter(Boolean).join(' · ');
            if (shortContext) metadata.append(el('span', shortContext, 'rp-episode-context'));
            const chip = el('span', null, 'rp-chip'); paintChip(chip, episodeStatus(item));
            open.setAttribute('aria-label', `${longName(item)}, ${chip.textContent}`);
            metadata.append(chip); open.append(el('span', episodeName(item), 'rp-episode-name'), metadata);
            label.append(check); row.append(label, open); group.rows.append(row);
        }
        target.replaceChildren(fragment);
        window.RepriseArtwork?.watchSeasonPosters(target);
        syncScroll(); $('rpMore').hidden = !state.cursor; renderSelection(); renderConfident(); refreshSeasonLinks();
    }
    function paintStatuses() {
        const byId = new Map(state.items.map(i => [i.id, i]));
        document.querySelectorAll('.rp-episode-open').forEach(open => {
            const item = byId.get(open.dataset.mediaId); if (!item) return;
            const chip = open.querySelector('.rp-chip'); paintChip(chip, episodeStatus(item));
            open.setAttribute('aria-label', `${longName(item)}, ${chip.textContent}`);
            open.parentElement.querySelector('input').disabled = !canSelect(item);
        });
        refreshSeasonLinks();
    }
    /* An episode can be ticked for analysis unless its file must be refreshed first (analysis refuses it) or it is already being analyzed. */
    const canSelect = item => !needsRefresh(item) && !activeJobFor(item.id);
    function renderSelection() {
        const n = state.selected.size, listed = new Set(state.items.map(i => i.id)), away = [...state.selected].filter(id => !listed.has(id)).length;
        $('rpSelectBar').hidden = !n;
        $('rpSelectCount').textContent = `${plural(n, 'episode')} selected` + (away ? `, ${away} not in this list` : '');
        $('rpAnalyze').textContent = n === 1 ? 'Analyze episode' : `Analyze ${n} episodes`;
        const pickable = state.items.filter(canSelect), all = pickable.length > 0 && pickable.every(i => state.selected.has(i.id)), toggle = $('rpSelectAll');
        toggle.hidden = pickable.length < 2; toggle.textContent = all ? 'Deselect all' : state.cursor ? `Select ${pickable.length} shown` : 'Select all'; /* with more pages to load, "all" would overstate it */
    }
    /* One click for a season: approve what the local vision model is sure of (its "high" confidence ones). They become the owner's own
       exact skips, like setting each by hand; nothing is sent to Plex. Shown only with a show and season picked. */
    function renderConfident() {
        const show = $('rpShow').value, season = $('rpSeason').value;
        const n = show && season ? state.items.reduce((sum, item) => sum + (item.show_title === show && Number(season) === item.season ? item.confident || 0 : 0), 0) : 0;
        const more = n && (state.cursor || $('rpSearch').value.trim()) ? ' or more' : '';
        const tools = $('rpSeasonTools'); tools.hidden = !n; if (!n) tools.open = false;
        $('rpApproveConfident').textContent = `Approve ${n}${more} sure ${n === 1 && !more ? 'suggestion' : 'suggestions'}`;
    }
    async function approveConfident() {
        const show = $('rpShow').value, seasonValue = $('rpSeason').value, season = Number(seasonValue);
        if (!show || !seasonValue || !confirm(`Approve the suggestions the AI model is sure about for ${show}, season ${season}? They become your own skips. Nothing goes to Plex until you send it.`)) return;
        const approve = $('rpApproveConfident'); approve.disabled = true;
        try {
            const result = await api('/api/reprise/approve-local-model', { method: 'POST', body: { show, season } });
            const left = result.skipped.length;
            message(`Approved ${plural(result.approved.length, 'suggestion')} as your own skips. Nothing was sent to Plex.` + (left ? ` ${plural(left, 'episode')} left as they were: ${result.skipped[0].reason}` : ''));
            await loadLibrary();
        } catch (error) { message(error.message, true); }
        approve.disabled = false;
    }
    async function loadLibraries() {
        if (state.libraries) return state.libraries;
        const data = await api('/api/libraries');
        return (state.libraries = (data.libraries || []).filter(l => l.server_id && l.server_type === 'plex'));
    }

    /* ── analysis ───────────────────────────────────────────────────────────────────────────────────────── */
    async function analyze(ids, next = false) {
        const usable = ids.filter(id => { const item = state.items.find(i => i.id === id) || (state.item?.id === id ? state.item : null); return !item || !needsRefresh(item); });
        if (!usable.length) return message('These files have changed since Reprise last read them. Refresh the library, then analyze them again.', true);
        try {
            const job = await api(next ? '/api/reprise/analyses/next' : '/api/reprise/analyses', { method: 'POST', body: { media_version_ids: usable } });
            if (job.id) state.jobMedia.set(job.id, job.media_version_ids || usable);
            usable.forEach(id => state.selected.delete(id));
            const skipped = ids.length - usable.length;
            message(`Analyzing ${plural(usable.length, 'episode')}. You can leave this page; results appear here when it finishes.` + (skipped ? ` ${plural(skipped, 'file')} changed and ${skipped === 1 ? 'was' : 'were'} skipped.` : ''));
            await loadQueue(); renderLibrary(); if (state.item) renderOutcome();
        } catch (error) {
            message(/couldn't do that|Request failed \(400\)/i.test(error.message) ? "Reprise couldn't start the analysis. The file may have changed or moved. Refresh the library and try again." : error.message, true);
        }
    }

    /* ── the open episode follows the list ──────────────────────────────────────────────────────────────── */
    /* A filter or search that leaves the open episode out closes it, so the review never shows an episode the list does not. With unsaved
       changes it stays open and says why, because closing would lose them. */
    function closeEpisode() {
        resetJump(); $('rpEditRanges').after($('rpJump'));
        ++reviewRequest; ++referenceRequest;
        $('rpVideo').removeAttribute('poster'); $('rpEpisodeStill').removeAttribute('src'); $('rpEpisodeStill').hidden = true;
        for (const id of ['rpVideo', 'rpReferenceVideo']) { const video = $(id); video.pause(); video.removeAttribute('src'); video.dataset.mediaId = ''; video.load(); }
        state.item = null; state.result = null; state.edits = []; state.changes = []; state.dirty = false;
        $('rpReview').hidden = true; $('rpOffList').hidden = true; delete $('repriseApp').dataset.episodeOpen;
        document.querySelectorAll('.rp-episode-open[aria-current]').forEach(row => row.removeAttribute('aria-current'));
    }
    function syncOffList() {
        const off = !!state.item && !matchesFilters(state.item); $('rpOffList').hidden = !off; if (!off) return;
        $('rpOffListText').textContent = "This episode isn't in the filtered list." + (state.dirty ? ' It stays open because you have unsaved changes.' : '');
    }
    function reconcileOpenEpisode() {
        const item = state.item; if (!item) return;
        if (matchesFilters(item) || state.dirty) return syncOffList();
        const name = episodeName(item); closeEpisode(); message(`Closed ${name}: it isn't in the filtered list.`);
    }

    /* ── opening an episode ─────────────────────────────────────────────────────────────────────────────── */
    async function openItem(item, force = false) {
        if (!force && state.dirty && !confirm('Discard unsaved review changes?')) return;
        resetJump(); $('rpEditRanges').after($('rpJump'));
        const keepStill = force && state.item?.id === item.id;
        const request = ++reviewRequest; ++referenceRequest;
        state.item = item; state.result = null; state.edits = []; state.dirty = false; state.changes = [];
        document.querySelectorAll('.rp-episode-open').forEach(row => { if (row.dataset.mediaId === item.id) row.setAttribute('aria-current', 'true'); else row.removeAttribute('aria-current'); });
        const ref = $('rpReferenceVideo'); ref.pause(); ref.removeAttribute('src'); ref.dataset.mediaId = ''; ref.hidden = true; $('rpReferencePreview').hidden = true; $('rpReference').value = '';
        $('rpReferenceAudio').replaceChildren(option('', 'Select audio')); $('rpReferenceState').textContent = 'Choose an episode to compare.'; $('rpCompare').open = false;
        $('repriseApp').dataset.episodeOpen = ''; $('rpReview').hidden = false;
        $('rpTimelineBlock').hidden = true; $('rpRangesBlock').hidden = true; $('rpSaveBar').hidden = true;
        $('rpEditRanges').hidden = true; if (!force) $('rpEditRanges').open = false;
        $('rpReviewHeading').textContent = episodeName(item); $('rpReviewContext').textContent = context(item);
        $('rpAnalyzeOne').hidden = true; $('rpAnalyzeNext').hidden = true;
        setOutcome('running', 'Loading this episode…', 'Reading the saved results.');
        const video = $('rpVideo'); video.pause(); $('rpVideoAudio').replaceChildren(option('', 'Select audio')); $('rpVideoAudioWrap').hidden = true; clear($('rpPublication'));
        Object.assign(video.dataset, { mediaId: item.id, duration: item.duration_ms || '0', origin: '0', preview: 'false', desired: '0' });
        $('rpVideoOrigin').textContent = ''; $('rpVideoPreview').hidden = true; $('rpVideoError').hidden = true;
        if (!keepStill) { video.removeAttribute('poster'); $('rpEpisodeStill').hidden = true; $('rpEpisodeStill').removeAttribute('src'); }
        video.src = '/api/reprise/media/' + encodeURIComponent(item.id) + '/stream'; video.load();
        renderReferences(); syncOffList(); clear($('rpRanges')); clear($('rpTimeline')); clear($('rpEvidence')); $('rpSave').disabled = true; $('rpAddKeep').disabled = true; $('rpSetSkip').disabled = true; toggleSpanForm(false); $('rpAnalyzeOne').disabled = true;
        if (!force) {
            $('rpReview').scrollIntoView({ block: 'start' });
            $('rpReviewHeading').focus({ preventScroll: true });
        }
        try {
            const result = await api(`/api/reprise/media/${encodeURIComponent(item.id)}/result`); if (request !== reviewRequest) return;
            state.result = result; setAudio($('rpVideoAudio'), result.identities);
            state.edits = (result.ranges || [...(result.proposed_ranges || []), ...(result.protected_keep_ranges || []), ...(result.eligible_skip_ranges || [])])
                .filter((r, i, a) => a.findIndex(x => x.id === r.id) === i).sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms).map(r => ({ ...r, originalAction: r.action }));
            renderReview(); loadEpisodeStill(item, result); await loadHistory(item.id, request);
            return request === reviewRequest;
        } catch (error) {
            if (request !== reviewRequest) return;
            setOutcome('error', "This episode's results couldn't be loaded.", error.message); fail(error);
        }
    }
    function loadEpisodeStill(item, result) {
        const duration = Number(result.duration_ms || item.duration_ms);
        if (!(duration > 0) || needsRefresh(result)) {
            $('rpVideo').removeAttribute('poster'); $('rpEpisodeStill').removeAttribute('src'); $('rpEpisodeStill').hidden = true;
            return;
        }
        const skip = state.edits.find(r => r.action === 'skip' && r.review_status === 'approved' && !isReplaced(r))
            || state.edits.find(r => r.action === 'skip' && r.review_status === 'proposed' && !isReplaced(r));
        const at = skip ? Math.min(skip.end_ms - 1, skip.start_ms + 1000) : Math.min(30_000, duration / 5);
        const still = $('rpEpisodeStill');
        const path = `/api/reprise/media/${encodeURIComponent(item.id)}/frame?t_ms=${Math.max(0, Math.min(duration - 1, Math.floor(at)))}&w=640`;
        if (still.getAttribute('src') !== path || still.hidden) still.src = path;
    }
    async function loadHistory(id, request) {
        if (!state.settings?.publication_available) return;
        try { const history = await api('/api/reprise/publications?media_version_id=' + encodeURIComponent(id)); if (request === reviewRequest && Array.isArray(history.items)) { state.changes = history.items; renderPublication(); } }
        catch (error) { if (request === reviewRequest) message("Reprise couldn't load the changes already sent to Plex: " + error.message, true); }
    }

    /* What the open episode's analysis amounts to, in one place a person looks first. */
    function setOutcome(stateName, title, body, extra) {
        const box = $('rpOutcome'); delete box.dataset.job; clear(box); box.dataset.state = stateName; box.append(el('strong', title));
        if (body) box.append(el('p', body)); if (extra) extra(box);
    }
    function renderOutcome() {
        const item = state.item, r = state.result; if (!item) return;
        const job = activeJobFor(item.id), analyzeBtn = $('rpAnalyzeOne');
        if (r) {
            // The open episode's own result is the freshest truth: keep its list row and header chip in step with it.
            item.analysis_status = r.analysis_status; item.freshness = r.freshness; item.stale = r.stale;
            const count = test => state.edits.filter(test).length;
            if (r.analysis_status === 'complete' && !state.dirty) { const owned = ownedKinds(), undecided = state.edits.filter(x => x.action === 'skip' && x.review_status === 'proposed' && !owned.has(x.kind)), open = undecided.filter(isSuggestion); item.ranges = { skip: count(x => x.action === 'skip'), keep: count(x => x.action === 'keep'), proposed: count(x => x.review_status === 'proposed'), approved: count(x => x.review_status === 'approved'), to_review: undecided.length - open.length, suggested: open.length, suggested_by: suggesterNames(open) }; }
        }
        paintStatuses();
        const stale = staleOf(r), again = !!r && ['failed', 'cancelled', 'unsupported'].includes(r.analysis_status);
        analyzeBtn.hidden = !r || needsRefresh(r) || !!job; analyzeBtn.disabled = analyzeBtn.hidden;
        const nextBtn = $('rpAnalyzeNext'); nextBtn.hidden = !r || needsRefresh(r) || !(!job || job.status === 'pending'); nextBtn.disabled = nextBtn.hidden;
        analyzeBtn.textContent = r?.analysis_status === 'complete' ? 'Analyze again' : again ? 'Try again' : 'Analyze';
        analyzeBtn.classList.toggle('primary', r?.analysis_status !== 'complete' || !!stale);
        if (job) {
            const pct = typeof job.progress?.percent === 'number' && (jobMediaIds(job) || []).length === 1 ? Math.max(0, Math.min(100, job.progress.percent)) : null;
            const held = job.recovery && job.recovery.state !== 'resumed' ? job.recovery.message : '';
            const running = job.status === 'running';
            const box = $('rpOutcome');
            if (box.dataset.job !== job.id) {
                setOutcome('running', '', '', node => {
                    node.append(el('p'), el('div', null, 'rp-bar'));
                    node.lastChild.append(el('span')); node.lastChild.setAttribute('role', 'progressbar');
                    node.lastChild.setAttribute('aria-label', 'Episode analysis');
                });
                box.dataset.job = job.id;
            }
            const [title, body, bar] = box.children;
            title.textContent = running ? 'Analyzing this episode…' : held || 'Waiting for its turn to be analyzed…';
            const detail = pct != null ? job.progress?.current_item : '';
            const bodyText = running ? detail || 'Results will appear here when it finishes.' : 'You can leave this page while it waits.';
            if (body.textContent !== bodyText) body.textContent = bodyText;
            bar.hidden = !running || pct == null;
            if (!bar.hidden) { bar.firstChild.style.width = pct + '%'; bar.setAttribute('aria-valuenow', String(Math.round(pct))); }
            return;
        }
        if (!r) return;
        const reasons = rawReasons(r), plain = [...new Set((r.reasons || []).filter(x => x !== 'unapproved_or_unverified').map(plainReason).filter(Boolean))];
        const details = box => { if (reasons.length) { const d = el('details'); d.append(el('summary', 'Details'), el('ul')); reasons.forEach(x => d.lastChild.append(el('li', x))); box.append(d); } };
        const mine = state.edits.filter(x => isOwnerSpan(x) && x.review_status === 'approved');
        if (mine.length && (stale ? stale.action === 'analyze' : !['complete', 'running'].includes(r.analysis_status))) {
            const who = joinAnd(mine.map(x => `the ${kindLabel(x.kind)} skip`));
            return setOutcome('found', `You set ${who} yourself.`, 'It can be sent to Plex without an analysis, and a later analysis never changes it.', details);
        }
        if (stale) {
            return setOutcome('stale', stale.message, stale.next, box => {
                if (stale.action === 'refresh') { const actions = el('div', null, 'rp-actions'); actions.append(button('Refresh library', startRefresh)); box.append(actions); }
                details(box);
            });
        }
        switch (r.analysis_status) {
            case 'complete': {
                const own = state.edits.filter(x => isOwnerSpan(x) && x.review_status === 'approved'), live = state.edits.filter(x => !isReplaced(x) && !own.includes(x)); /* what is left once the skips you set have replaced their types */
                const suggestions = live.filter(isSuggestion), suggestionsOpen = suggestions.filter(x => x.review_status === 'proposed').length;
                const names = suggesterNames(suggestions), plexOnly = names.length === 1 && names[0] === 'Plex', noun = plexOnly ? 'Plex suggestion' : 'suggestion';
                const skip = live.filter(x => x.action === 'skip' && !isSuggestion(x)).length, keep = live.filter(x => x.action === 'keep').length;
                const pending = live.filter(x => x.action === 'skip' && x.review_status === 'proposed' && !isSuggestion(x)).length;
                if (!state.edits.length) {
                    return setOutcome('none', 'No repeated intro or credits found.',
                        plain[0] || 'Reprise compared this episode with other episodes of the same season, but nothing matched closely enough to suggest a skip.',
                        box => { plain.slice(1).forEach(sentence => box.append(el('p', sentence))); details(box); });
                }
                const parts = joinAnd([skip ? plural(skip, 'section') + ' it can skip' : '', suggestions.length ? plural(suggestions.length, noun) : '', keep ? plural(keep, 'protected scene') : '']);
                const plexNote = suggestionsOpen ? ` ${plexOnly ? 'Plex suggestions are' : 'Suggestions are'} not confirmed by Reprise; approve each one yourself only if it is right.` : '';
                const next = !skip && !suggestions.length ? 'There is nothing to skip here. Protected scenes are never skipped.' : pending
                    ? `${plural(pending, 'section')} still need${pending === 1 ? 's' : ''} your review. Nothing is skipped until you approve it and save.${plexNote}` : suggestionsOpen
                        ? `Nothing is skipped until you approve it and save.${plexNote}` : 'Every section has a decision. Save the review to keep your choices.';
                if (own.length) {
                    const who = joinAnd(own.map(x => `the ${kindLabel(x.kind)} skip`));
                    return setOutcome('found', `You set ${who} yourself.`, `Reprise skips exactly what you set, even where it could not confirm it, and leaves out anything else it found for ${own.length === 1 ? 'that part' : 'those parts'}.${parts ? ` It also found ${parts}.` : ''}${pending ? ` ${plural(pending, 'section')} still need${pending === 1 ? 's' : ''} your review.` : ''} ${state.dirty ? 'Save the review to keep your changes.' : 'Nothing is sent to Plex until you send it.'}`, details);
                }
                if (!skip && suggestions.length) {
                    const headline = plain[0] && !names.some(n => plain[0].startsWith(n)) ? plain[0] + ' ' : '';
                    return setOutcome('suggested', `${joinAnd(names)} suggested ${plural(suggestions.length, 'section')} to skip, but Reprise could not confirm ${suggestions.length === 1 ? 'it' : 'them'}.`, headline + next, details);
                }
                return setOutcome('found', `Reprise found ${parts}.`, next, details);
            }
            case 'failed': case 'unsupported': case 'cancelled': {
                const title = r.analysis_status === 'cancelled' ? 'The analysis was cancelled.' : r.analysis_status === 'unsupported' ? "Reprise can't analyze this file." : 'The analysis could not finish.';
                return setOutcome('failed', title, plain[0] || 'Try again. If it keeps failing, Settings, Logs shows what went wrong.', details);
            }
            case 'running': return setOutcome('running', 'An analysis is in progress for this episode.', 'The results will appear here when it finishes.');
            default:
                return setOutcome('idle', "This episode hasn't been analyzed yet.", 'Choose Analyze to find repeated intros and credits. Reprise compares it with other episodes of the same season.', details);
        }
    }

    function renderFacts() {
        const dl = $('rpFacts'); clear(dl); const item = state.item, r = state.result || {}; if (!item) return;
        const rows = [['Show', item.show_title], ['Episode', seasonEpisode(item)], ['Duration', r.duration_ms || item.duration_ms ? ms(r.duration_ms || item.duration_ms) : ''],
            ['Analysis', r.analysis_status || item.analysis_status], ['File', r.freshness || item.freshness]];
        (r.identities || item.identities || []).forEach((id, n) => {
            const tag = (r.identities || item.identities).length > 1 ? ` (copy ${n + 1})` : '';
            rows.push([`Plex item${tag}`, id.rating_key], [`Media / part / audio${tag}`, [id.media_id, id.part_id, id.audio_stream_id].join(' / ')]);
            if (Number(id.part_size_bytes) > 0) rows.push([`File size${tag}`, (Number(id.part_size_bytes) / 1e6).toFixed(2) + ' MB']);
        });
        if (r.result_revision != null) rows.push(['Result revision', String(r.result_revision)]);
        rows.filter(([, v]) => v !== '' && v != null).forEach(([k, v]) => dl.append(el('dt', k), el('dd', String(v))));
    }

    /* ── references and playback ────────────────────────────────────────────────────────────────────────── */
    function renderReferences() {
        const select = $('rpReference'), previous = select.value; select.replaceChildren(option('', 'Choose an episode'));
        const candidates = state.items.filter(i => i.id !== state.item?.id && (!state.item?.show_title || i.show_title === state.item.show_title));
        const names = candidates.map(i => [seasonEpisode(i), episodeName(i)].filter(Boolean).join(' · '));
        candidates.forEach((i, n) => {
            const copies = names.filter(x => x === names[n]).length, sizes = (i.identities || []).map(id => Number(id.part_size_bytes)).filter(x => x > 0);
            select.append(option(i.id, names[n] + (copies > 1 && sizes.length ? ` · ${(sizes[0] / 1e6).toFixed(1)} MB copy` : '')));
        });
        if ([...select.options].some(o => o.value === previous)) select.value = previous;
    }
    function fileTime(video) { return Math.round((Number(video.dataset.origin) || 0) + (video.currentTime || 0) * 1000); }
    function playBounded(video, start, end) {
        video.dataset.desired = start; const origin = Number(video.dataset.origin) || 0;
        if (video.dataset.preview === 'true' && (start < origin || end > origin + Number(video.dataset.previewDuration))) {
            message('This section is outside the current preview. Create another preview.', true); $(video.id === 'rpVideo' ? 'rpVideoPreview' : 'rpReferencePreview').hidden = false; return;
        }
        if (video._rpStop) video.removeEventListener('timeupdate', video._rpStop);
        video.pause(); video.currentTime = Math.max(0, (start - origin) / 1000);
        const stop = () => { if (fileTime(video) >= end || video.ended) { video.pause(); video.removeEventListener('timeupdate', stop); } };
        video._rpStop = stop; video.addEventListener('timeupdate', stop); video.play().catch(error => { video.removeEventListener('timeupdate', stop); fail(error); });
        video.scrollIntoView({ block: 'nearest' }); /* the player may be far above the section being previewed */
    }
    function setAudio(select, identities) {
        const ids = [...new Set((identities || []).map(i => i.audio_stream_id).filter(Boolean))]; select.replaceChildren(option('', 'Select audio'));
        ids.forEach((id, n) => select.append(option(id, `Audio track ${n + 1}`))); if (ids.length === 1) select.value = ids[0];
        if (select.id === 'rpVideoAudio') $('rpVideoAudioWrap').hidden = ids.length < 2;
        $(select.id === 'rpVideoAudio' ? 'rpVideoPreview' : 'rpReferencePreview').hidden = !select.value || !$(select.id === 'rpVideoAudio' ? 'rpVideoError' : 'rpReferenceVideo').dataset.failed && select.id === 'rpReferenceAudio';
        if (select.id === 'rpVideoAudio') $('rpVideoPreview').hidden = $('rpVideoError').hidden;
    }
    async function loadReference(id) {
        const request = ++referenceRequest, video = $('rpReferenceVideo'), audio = $('rpReferenceAudio');
        video.pause(); video.hidden = true; audio.replaceChildren(option('', 'Select audio')); audio.disabled = true;
        Object.assign(video.dataset, { mediaId: id, duration: '0', origin: '0', preview: 'false', desired: '0' });
        $('rpReferenceOrigin').textContent = ''; $('rpReferencePreview').hidden = true;
        video.src = '/api/reprise/media/' + encodeURIComponent(id) + '/stream'; video.load();
        try {
            const result = await api('/api/reprise/media/' + encodeURIComponent(id) + '/result');
            if (request !== referenceRequest) return false;
            video.dataset.duration = result.duration_ms || '0'; setAudio(audio, result.identities); audio.disabled = false; video.hidden = false; return true;
        } catch (error) { if (request !== referenceRequest) return false; throw error; }
    }
    async function makePreview(video, audio, trigger, note) {
        const mediaId = video.dataset.mediaId, duration = Number(video.dataset.duration), desired = Number(video.dataset.desired || fileTime(video));
        if (!mediaId || !duration || !audio.value) { message('Choose an audio track and a valid episode before creating a preview.', true); return; }
        const start = Math.max(0, Math.min(duration - 1, desired - 15000)), end = Math.min(duration, start + 90000); trigger.disabled = true; note.textContent = 'Preparing a playable preview…';
        try {
            let job = await api('/api/reprise/media/' + encodeURIComponent(mediaId) + '/preview', { method: 'POST', body: { start_ms: start, end_ms: end, audio_stream_id: audio.value } });
            while (!['completed', 'complete', 'failed', 'cancelled'].includes(job.status)) { await new Promise(resolve => setTimeout(resolve, 1500)); if (video.dataset.mediaId !== mediaId) return; job = await api('/api/reprise/jobs/' + encodeURIComponent(job.id)); }
            if (video.dataset.mediaId !== mediaId) return;
            if (!job.preview || !job.preview.url || job.status === 'failed' || job.status === 'cancelled') throw new Error(job.error || 'The preview could not be created.');
            const url = new URL(job.preview.url, location.origin); if (url.origin !== location.origin) throw new Error('Invalid preview address.');
            if (!Number.isInteger(job.preview.origin_ms) || !Number.isInteger(job.preview.duration_ms) || job.preview.duration_ms <= 0) throw new Error('Preview timing is unavailable.');
            Object.assign(video.dataset, { origin: String(job.preview.origin_ms), previewDuration: String(job.preview.duration_ms), preview: 'true' });
            video.src = url.pathname + url.search; video.addEventListener('loadedmetadata', () => { video.currentTime = Math.max(0, (desired - job.preview.origin_ms) / 1000); }, { once: true });
            if (video.id === 'rpVideo') video.addEventListener('loadeddata', () => { $('rpVideoError').hidden = true; }, { once: true }); /* the preview plays, so the earlier "can't play this file" no longer applies */
            video.load();
            note.textContent = 'This preview starts at ' + ms(job.preview.origin_ms) + ' in the episode and covers about 90 seconds.'; trigger.hidden = true;
        } catch (error) { note.textContent = error.message; } finally { trigger.disabled = false; }
    }

    /* ── the review ─────────────────────────────────────────────────────────────────────────────────────── */
    /* The "Set a skip exactly" form (see isOwnerSpan). */
    function toggleSpanForm(open) {
        if (!open && jumpTrigger === $('rpSpanJump')) resetJump();
        $('rpSpanForm').hidden = !open; $('rpSetSkip').setAttribute('aria-expanded', String(open));
        if (open) $('rpSpanStart').focus(); else $('rpSpanForm').reset();
    }
    function renderReview(rebuild = true) {
        const r = state.result; if (!r) return;
        state.edits.forEach(range => rangeViews.get(range)?.update()); /* a skip you set changes what the others of its type say */
        const duration = Number(r.duration_ms || state.item?.duration_ms || 0); $('rpDuration').textContent = duration ? ms(duration) : '';
        const timeline = $('rpTimeline'), tracks = new Map(); clear(timeline);
        const bar = (track, a, b, title) => {
            if (!(0 <= a && a < b && a < duration)) return;
            if (!tracks.has(track)) tracks.set(track, el('div', null, 'rp-timeline-lane'));
            const segment = el('span', null, `rp-timeline-segment ${track}`);
            segment.style.left = `${a / duration * 100}%`; segment.style.width = `${(Math.min(duration, b) - a) / duration * 100}%`;
            segment.title = title; tracks.get(track).append(segment);
        };
        if (duration && r.freshness === 'current') {
            for (const range of state.edits) {
                if (range.review_status === 'rejected' || isReplaced(range)) continue;
                const track = range.action === 'keep' ? 'keep' : range.review_status === 'approved' ? 'skip' : 'suggested';
                bar(track, range.start_ms, range.end_ms, `${kindLabel(range.kind)}: ${ms(range.start_ms)}–${ms(range.end_ms)}`);
            }
            for (const e of r.evidence || []) bar('evidence', e.start_ms, e.end_ms, `${verdictLabel(e.verdict)} ${ms(e.start_ms)}–${ms(e.end_ms)}`);
        }
        for (const label of $('rpTimelineLegend').children) {
            const lane = tracks.get(label.dataset.track);
            label.hidden = !lane; if (lane) timeline.append(lane);
        }
        $('rpTimelineBlock').hidden = !tracks.size; $('rpRangesBlock').hidden = !state.edits.length;
        if (rebuild) {
            if (jumpTrigger && jumpTrigger !== $('rpSpanJump')) resetJump();
            if (!jumpTrigger) $('rpEditRanges').after($('rpJump'));
            const list = $('rpRanges'); clear(list);
            state.edits.forEach(range => renderRange(list, range));
            renderEvidence(); renderFacts(); renderPublication();
        }
        // A skip you set yourself needs only the file as Reprise read it; everything else needs an analysis that counts.
        const fileOk = r.freshness === 'current' || staleOf(r)?.action === 'analyze', analysed = r.freshness === 'current' && r.analysis_status === 'complete';
        $('rpEditRanges').hidden = !fileOk;
        $('rpSave').disabled = !state.dirty || !fileOk; $('rpDiscard').disabled = !state.dirty; $('rpAddKeep').disabled = !analysed; $('rpSetSkip').disabled = !fileOk;
        $('rpSaveBar').hidden = !state.dirty;
        $('rpSaveState').textContent = !fileOk ? 'This file has changed, so its review can’t be saved until the library is refreshed.' : state.dirty ? 'You have unsaved changes.' : analysed ? 'Saving a review never changes Plex.' : 'There is no up-to-date analysis of this episode. A skip you set yourself can still be saved and sent.';
        syncOffList(); renderOutcome();
    }
    function renderEvidence() {
        const box = $('rpEvidence'), r = state.result; clear(box);
        const codes = (r.reasons || []).filter(isCode); if (codes.length) box.append(el('p', 'Reason codes (for bug reports): ' + codes.join(', '), 'rp-note'));
        const evidence = r.evidence || [];
        if (!evidence.length) { box.append(el('p', 'Reprise has nothing to show here for this episode.', 'rp-state')); return; }
        evidence.forEach(e => {
            const row = el('div', null, 'rp-evidence-row'), head = el('div', null, 'rp-actions');
            head.append(el('strong', ms(e.start_ms) + ' – ' + ms(e.end_ms)), el('span', verdictLabel(e.verdict), 'rp-chip'));
            row.append(head, el('p', plainEvidence(e.reason), 'rp-note'));
            if (e.reference_version_id && e.reference_start_ms != null && e.reference_end_ms != null) {
                row.append(button('Compare with the matching episode', async () => {
                    try {
                        if (!await loadReference(e.reference_version_id)) return;
                        $('rpReferenceState').textContent = 'Showing the matching part of the other episode.'; $('rpCompare').open = true;
                        playBounded($('rpVideo'), e.start_ms, e.end_ms); playBounded($('rpReferenceVideo'), e.reference_start_ms, e.reference_end_ms);
                    } catch (error) { fail(error); }
                }));
            }
            box.append(row);
        });
    }
    function renderRange(list, range) {
        const known = rangeViews.get(range); if (known) { list.append(known.box); return; }
        const id = ++uid, box = el('details', null, 'rp-range'), summary = el('summary'), name = el('span', null, 'rp-range-name'), bounds = el('span', null, 'rp-range-bounds'), chip = el('span', null, 'rp-chip');
        const badge = el('span', null, 'rp-chip'), radios = [];
        box.open = !range.id && (range.origin === 'manual' || range.origin === 'owner');
        const updateSummary = () => {
            name.textContent = (range.action === 'keep' ? 'Keep ' : 'Skip ') + kindLabel(range.kind);
            bounds.textContent = ms(range.start_ms) + ' – ' + ms(range.end_ms) + (range.end_ms > range.start_ms ? ` (${Math.round((range.end_ms - range.start_ms) / 1000)} s)` : '');
            chip.textContent = decisionLabel(range.review_status) + (range.locked ? ' · Locked' : ''); chip.dataset.tone = range.review_status === 'approved' ? 'positive' : range.review_status === 'rejected' ? 'danger' : 'accent';
            if (isSuggestion(range)) { badge.textContent = suggestionBadge(range) + (range.review_status === 'approved' ? ' · approved by you' : ''); badge.dataset.tone = 'info'; chip.hidden = range.review_status === 'approved' && !range.locked; }
            if (isOwnerSpan(range)) { badge.textContent = 'Set by you'; badge.dataset.tone = 'info'; }
            jump.hidden = range.action !== 'skip' || range.review_status === 'rejected' || isReplaced(range) || state.result?.freshness !== 'current';
            if (isReplaced(range)) { chip.textContent = 'Replaced by your skip'; chip.dataset.tone = 'info'; chip.hidden = false; }
        };
        const changed = () => {
            if (jumpTrigger === jump) resetJump();
            if (isSuggestion(range) && range.review_status === 'approved') range.acknowledged = true;
            const was = state.dirty; state.dirty = true; updateSummary(); renderReview(false); if (!was) renderPublication();
        };
        summary.append(name, bounds, ...(isSuggestion(range) || isOwnerSpan(range) ? [badge] : []), chip); box.append(summary);
        const body = el('div', null, 'rp-range-body'); body.append(el('p', isOwnerSpan(range) ? 'You set this skip yourself. It is skipped exactly as set, even where Reprise could not confirm it, and it replaces every other skip of this type.' : plainReason(range.reason || range.reason_code || '') || 'Added by you.', 'rp-note'));
        const seg = el('div', null, 'rp-seg'); seg.setAttribute('role', 'radiogroup'); seg.setAttribute('aria-label', 'Your decision');
        const syncRadios = () => radios.forEach(input => { input.checked = input.value === (range.review_status || 'proposed'); });
        const confirmBox = el('div', null, 'rp-plex-confirm'); confirmBox.hidden = true; confirmBox.setAttribute('role', 'group'); confirmBox.setAttribute('aria-label', 'Confirm approving a suggestion');
        const confirmActions = el('div', null, 'rp-actions');
        confirmActions.append(button('Approve it', () => { range.review_status = 'approved'; range.acknowledged = true; confirmBox.hidden = true; syncRadios(); changed(); }), button('Not now', () => { confirmBox.hidden = true; syncRadios(); }, 'rp-btn quiet'));
        confirmBox.append(el('p', `${joinAnd(suggesters(range))} found this, Reprise could not confirm it. Approve it only if it is right.`), confirmActions);
        (isOwnerSpan(range) ? [['approved', 'Approve'], ['rejected', 'Reject']] : [['approved', 'Approve'], ['rejected', 'Reject'], ['proposed', 'Decide later']]).forEach(([value, text]) => {
            const label = el('label'), input = el('input'); input.type = 'radio'; input.name = 'decision-' + id; input.value = value; input.checked = (range.review_status || 'proposed') === value;
            input.addEventListener('change', () => {
                if (value === 'approved' && isSuggestion(range) && range.review_status !== 'approved') { syncRadios(); confirmBox.hidden = false; return; }
                range.review_status = value; changed();
            }); radios.push(input); label.dataset.value = value; label.append(input, el('span', text)); seg.append(label);
        });
        const unsaved = isOwnerSpan(range) && !range.id; /* a skip just set has nothing to decide: it is approved, and Remove takes it back */
        const actions = el('div', null, 'rp-actions');
        const jump = button('Play the jump', () => playJump(jump, range.start_ms, range.end_ms));
        jump.setAttribute('aria-expanded', 'false'); jump.setAttribute('aria-controls', 'rpJump');
        actions.append(...(unsaved ? [] : [seg]), button('Play this section', () => { resetJump(); playBounded($('rpVideo'), range.start_ms, range.end_ms); }), jump);
        box.addEventListener('toggle', () => { if (!box.open && jumpTrigger === jump) resetJump(); });
        if ((range.origin === 'manual' || range.origin === 'owner') && !range.id) actions.append(button('Remove', () => { if (jumpTrigger === jump) resetJump(); state.edits = state.edits.filter(edit => edit !== range); state.dirty = true; renderReview(); $(unsaved ? 'rpSetSkip' : 'rpAddKeep').focus(); }, 'rp-btn quiet'));
        body.append(actions, confirmBox);
        const fine = el('details', null, 'rp-fine'), grid = el('div', null, 'rp-fine-grid'); fine.append(el('summary', 'Fine-tune this section'), grid);
        const numberField = (text, key) => {
            const wrap = el('div', null, 'rp-set'), label = el('label', text), input = el('input'); input.type = 'number'; input.min = '0'; input.step = '1'; input.value = range[key] ?? '';
            input.addEventListener('input', () => { range[key] = input.value === '' ? NaN : Number(input.value); changed(); }); label.append(input);
            wrap.append(label, button('Use current time', () => { const v = fileTime($('rpVideo')); range[key] = v; input.value = String(v); changed(); })); return wrap;
        };
        const selectField = (text, key, values) => {
            const label = el('label', text), input = el('select'); values.forEach(([v, t]) => input.append(option(v, t))); input.value = range[key] ?? '';
            input.addEventListener('change', () => { range[key] = input.value; changed(); }); label.append(input); return label;
        };
        grid.append(numberField('Start (milliseconds)', 'start_ms'), numberField('End (milliseconds)', 'end_ms'),
            ...(isOwnerSpan(range) ? [] : [selectField('What to do', 'action', range.id && range.originalAction !== 'keep' ? [['skip', 'Skip it'], ['keep', 'Keep it']] : [['keep', 'Keep it']])]),
            selectField('Type', 'kind', isOwnerSpan(range) ? [['intro', 'Intro'], ['credits', 'Credits']] : [['intro', 'Intro'], ['credits', 'Credits'], ['recap', 'Recap'], ['preview', 'Next-episode preview']]));
        const lock = el('label', null, 'rp-check'), check = el('input'); check.type = 'checkbox'; check.checked = !!range.locked;
        check.addEventListener('change', () => { range.locked = check.checked; changed(); }); lock.append(check, document.createTextNode('Lock this section so a new analysis never changes it'));
        if (!isOwnerSpan(range)) fine.append(lock); /* a skip you set is always locked */
        body.append(fine); box.append(body); updateSummary(); rangeViews.set(range, { box, update: updateSummary }); list.append(box);
    }
    async function saveReview() {
        const duration = Number(state.result?.duration_ms || state.item?.duration_ms || 0);
        if (state.edits.some(r => !Number.isInteger(r.start_ms) || !Number.isInteger(r.end_ms) || r.start_ms < 0 || r.start_ms >= r.end_ms || (duration && r.end_ms > duration))) return message('Each section needs a start before its end, inside the episode.', true);
        const edits = state.edits.map(r => isOwnerSpan(r) && !r.id
            ? { range_id: null, kind: r.kind, start_ms: r.start_ms, end_ms: r.end_ms, review_status: 'approved', acknowledge_owner_span: true }
            : { range_id: r.id || null, action: r.action, kind: r.kind, start_ms: r.start_ms, end_ms: r.end_ms, review_status: r.review_status || 'proposed', locked: !!r.locked, reason: r.reason || '', ...(isSuggestion(r) && r.review_status === 'approved' && r.acknowledged ? { acknowledge_suggestion: true } : {}), ...(isOwnerSpan(r) && r.review_status === 'approved' ? { acknowledge_owner_span: true } : {}) });
        try { $('rpSave').disabled = true; await api(`/api/reprise/media/${encodeURIComponent(state.item.id)}/review`, { method: 'PATCH', body: { expected_revision: state.result.result_revision ?? 0, edits } }); state.dirty = false; await openItem(state.item, true); message('Review saved. Nothing was sent to Plex.'); }
        catch (error) { fail(error); $('rpSave').disabled = false; }
    }

    /* Per-episode Plex publication. The master switch is on the Sharing page; everything here stays confirmation-gated. */
    function renderPublication() {
        const root = $('rpPublication'); clear(root);
        const identities = state.result?.identities || state.item?.identities || [];
        if (!identities.length) { root.append(el('p', "Reprise hasn't matched this file to an item in Plex yet, so it can't be sent. Refresh the library first.", 'rp-state')); return; }
        const label = el('label', 'Which Plex copy'), select = el('select');
        identities.forEach((id, i) => select.append(option(String(i), `Plex item ${id.rating_key} · media ${id.media_id} · part ${id.part_id} · audio ${id.audio_stream_id}`))); label.append(select); root.append(label);
        const available = state.settings?.publication_available, enabled = state.settings?.writes_enabled;
        if (!available || !enabled) root.append(el('p', 'Sending to Plex is off, so nothing can be sent.', 'rp-note'));
        const prepare = button('Preview the change for Plex', async () => {
            try { const result = await api('/api/reprise/publications/prepare', { method: 'POST', body: { media_version_id: state.item.id, expected_revision: state.result.result_revision, identity: identities[Number(select.value)] } }); state.changes.unshift(result); renderPublication(); } catch (error) { fail(error); }
        });
        prepare.disabled = !available || !enabled || state.dirty || state.result?.result_revision == null; root.append(prepare);
        state.changes.forEach(change => {
            const row = el('div', null, 'rp-job'), info = el('div', null, 'rp-job-main'); info.append(el('strong', CHANGE_STATUS[change.status] || 'Change for Plex'), el('span', change.message || change.reason || '', 'rp-note')); row.append(info);
            const summaryValid = [change.before_markers, change.after_markers].every(markers => Array.isArray(markers) && markers.every(marker => typeof marker.type === 'string' && marker.rating_key != null && Number.isInteger(marker.start_ms) && Number.isInteger(marker.end_ms)));
            if (summaryValid) {
                for (const [heading, markers] of [['In Plex now', change.before_markers], ['After this change', change.after_markers]]) {
                    info.append(el('strong', heading));
                    if (!markers.length) info.append(el('span', 'None', 'rp-note')); else markers.forEach(marker => info.append(el('span', marker.type + ' · ' + ms(marker.start_ms) + ' – ' + ms(marker.end_ms) + ' · item ' + marker.rating_key + (marker.unchanged ? ' · already in Plex, left as it is' : ''), 'rp-note')));
                }
            }
            if (change.status === 'prepared') {
                const apply = button('Send to Plex', async () => { if (!confirm('Send this change to Plex?')) return; try { Object.assign(change, await api('/api/reprise/publications/' + encodeURIComponent(change.id) + '/apply', { method: 'POST', body: {} })); renderPublication(); } catch (error) { fail(error); } }, 'rp-btn primary');
                apply.disabled = !summaryValid; if (apply.disabled) info.append(el('span', "Reprise can't show what would change, so it won't send this.", 'rp-note')); row.append(apply);
            }
            if (change.status === 'applying' || change.status === 'undoing') {
                info.append(el('span', "This change was interrupted. Check what happened. Reprise won't send it again by itself.", 'rp-note'));
                row.append(button('Check what happened', async () => { try { Object.assign(change, await api('/api/reprise/publications/' + encodeURIComponent(change.id) + '/recover', { method: 'POST', body: {} })); renderPublication(); } catch (error) { fail(error); } }));
            }
            if (change.status === 'uncertain') {
                info.append(el('span', "Reprise can't tell whether this went through. It won't try again by itself. Check Plex again settles it when Plex's markers are exactly what they were before or what Reprise sent.", 'rp-note'));
                row.append(button('Check Plex again', async () => { try { Object.assign(change, await api('/api/reprise/publications/' + encodeURIComponent(change.id) + '/resolve', { method: 'POST', body: {} })); renderPublication(); } catch (error) { fail(error); } }));
            }
            if (change.status === 'applied') row.append(button('Undo', async () => { if (!confirm('Undo this change in Plex?')) return; try { Object.assign(change, await api(`/api/reprise/publications/${encodeURIComponent(change.id)}/undo`, { method: 'POST', body: {} })); renderPublication(); } catch (error) { fail(error); } }));
            root.append(row);
        });
    }

    /* ── activity: what Reprise is doing and what happened ──────────────────────────────────────────────── */
    function describeJob(job) {
        const ids = jobMediaIds(job), terminal = terminalJob(job.status);
        if (job.operation === 'refresh') {
            /* A refresh that could not read some episodes still did its job: say which ones and why, one line each, so nothing about it looks like a failure. */
            const r = job.refresh, skipped = r && r.skipped || 0, items = r && Array.isArray(r.skipped_items) ? r.skipped_items : [];
            const done = terminal && r ? `Added or updated ${plural(r.registered, 'episode')}` + (skipped ? `; ${plural(skipped, 'episode')} could not be read and kept their earlier entries` : '') + (r.removed ? `; ${r.removed} removed (no longer in Plex).` : '.') : '';
            const notes = items.map(item => `${item.episode}: ${item.reason}.`);
            if (skipped > items.length) notes.push(`${plural(skipped - items.length, 'more episode')} not listed.`);
            return { title: 'Refreshing the library', detail: done, notes };
        }
        if (job.operation === 'preview') return { title: 'Preparing a playable preview', detail: '' };
        let title = 'Analyzing episodes';
        if (ids) { const only = ids.length === 1 ? state.items.find(i => i.id === ids[0]) : null; title = only ? `Analyzing ${episodeName(only)}` : `Analyzing ${plural(ids.length, 'episode')}`; }
        const outcome = job.outcome && typeof job.outcome === 'object' ? job.outcome : null;
        let detail = '';
        if (terminal) {
            if (outcome && outcome.message) detail = outcome.message;
            else if (job.status === 'completed') detail = 'Finished. Open an episode to see what was found.';
            else if (job.status === 'cancelled') detail = 'Cancelled.';
            else detail = 'Failed. Settings, Logs shows what went wrong.';
        }
        /* Episodes whose file was gone or changed were left out; the rest ran. Name them like a refresh does. */
        const a = job.analysis, items = a && Array.isArray(a.skipped_items) ? a.skipped_items : [];
        const notes = items.map(item => `${item.episode}: ${item.reason}.`);
        if (a && a.skipped > items.length) notes.push(`${plural(a.skipped - items.length, 'more episode')} not listed.`);
        return { title, detail, notes };
    }
    function renderJobRow(job) {
        const terminal = terminalJob(job.status), { title, detail, notes = [] } = describeJob(job);
        const recovery = job.recovery && typeof job.recovery === 'object' ? job.recovery : null, held = recovery && recovery.state !== 'resumed';
        if (terminal && recovery?.state === 'resumed') notes.unshift(recovery.message + '.');
        let row = activityRows.get(job.id);
        if (!row) {
            row = el('div', null, 'rp-job');
            const main = el('div', null, 'rp-job-main'), bar = el('div', null, 'rp-bar'), diagnostics = el('details');
            bar.setAttribute('role', 'progressbar'); bar.append(el('span'));
            diagnostics.append(el('summary', 'Details'), el('ul', null, 'rp-job-warn rp-note'));
            main.append(el('strong'), el('span', null, 'rp-note'), bar, diagnostics);
            row.append(main, el('div', null, 'rp-job-actions')); activityRows.set(job.id, row);
        }
        const [main, group] = row.children, [label, note, bar, diagnostics] = main.children;
        row.dataset.status = job.status;
        const pct = typeof job.progress?.percent === 'number' ? Math.max(0, Math.min(100, job.progress.percent)) : null;
        const when = job.created_at ? new Date(job.created_at) : null, ago = when && !Number.isNaN(+when) ? when.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
        const status = terminal ? (detail || (job.status === 'completed' ? 'Finished.' : job.status)) :
            [held ? recovery.message : job.status === 'running' ? 'Running' : 'Waiting', !held && job.pause_requested ? 'pause requested' : '', recovery && !held ? recovery.message : '', pct != null && job.status === 'running' ? Math.round(pct) + '%' : '', job.progress?.current_item || ''].filter(Boolean).join(' · ');
        label.textContent = title; note.textContent = status + (terminal && ago ? ` (${ago})` : '');
        bar.hidden = terminal || pct == null || job.status !== 'running';
        if (!bar.hidden) {
            bar.firstChild.style.width = pct + '%'; bar.setAttribute('aria-valuenow', String(Math.round(pct))); bar.setAttribute('aria-label', title);
        }
        diagnostics.hidden = !terminal || !notes.length;
        const source = JSON.stringify(notes);
        if (!diagnostics.hidden && diagnostics.dataset.source !== source) {
            diagnostics.dataset.source = source; diagnostics.lastChild.replaceChildren(...notes.map(text => el('li', text)));
        }
        const actions = terminal ? [] : job.pause_requested ? ['resume', 'cancel'] : job.status === 'running' ? ['pause', 'cancel'] : ['pending', 'queued'].includes(job.status) ? ['cancel'] : [];
        if (group.dataset.actions !== actions.join()) {
            group.dataset.actions = actions.join(); group.hidden = !actions.length;
            group.replaceChildren(...actions.map(action => button(action[0].toUpperCase() + action.slice(1), async () => {
                try { await api('/api/reprise/jobs/' + encodeURIComponent(job.id) + '/' + action, { method: 'POST', body: {} }); await loadQueue(); } catch (error) { fail(error); }
            })));
        }
        return row;
    }
    const olderJobs = button('', () => { state.showOlder = !state.showOlder; renderActivity(); }, 'rp-btn quiet rp-activity-more');
    function renderActivity() {
        const jobs = state.jobs.slice().sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
        const active = jobs.filter(j => !terminalJob(j.status)), finished = jobs.filter(j => terminalJob(j.status));
        const root = $('rpQueue'), section = $('rpLibraryActivity'); section.hidden = !jobs.length;
        section.classList.toggle('is-active', !!active.length);
        const job = active.length === 1 ? active[0] : null;
        const percent = job?.status === 'running' && typeof job.progress?.percent === 'number' ? ` · ${Math.round(Math.max(0, Math.min(100, job.progress.percent)))}%` : '';
        $('rpActivityStatus').textContent = active.length ? `${active.length} active${percent}` : '';
        const shown = active.concat(state.showOlder ? finished : finished.slice(0, 2));
        const ids = new Set(shown.map(job => job.id));
        for (const [id, row] of activityRows) if (!ids.has(id)) { row.remove(); activityRows.delete(id); }
        shown.forEach((job, i) => {
            const row = renderJobRow(job);
            if (root.children[i] !== row) root.insertBefore(row, root.children[i] || null);
        });
        if (finished.length > 2) {
            olderJobs.textContent = state.showOlder ? 'Show less' : `Show ${finished.length - 2} earlier`;
            if (!olderJobs.isConnected) root.append(olderJobs);
        } else olderJobs.remove();
    }
    async function loadQueue() {
        clearTimeout(queueTimer);
        let delay = 10000;
        try {
            const data = await api('/api/reprise/jobs'), jobs = data.items;
            if (!Array.isArray(jobs)) throw new Error('The activity response was incomplete.');
            const checkedEpisode = state.item?.id, openJob = checkedEpisode && activeJobFor(checkedEpisode);
            $('rpActivityError').hidden = true;
            const wasActive = new Set(state.jobs.filter(j => !terminalJob(j.status)).map(j => j.id));
            state.jobs = jobs; let finishedRefresh = false, finishedAnalysis = false, finishedSkipped = 0;
            for (const job of jobs) {
                const terminal = terminalJob(job.status), before = state.seenJobs.get(job.id);
                if (job.operation === 'refresh') { if (!terminal) activeRefreshes.add(job.id); else if (activeRefreshes.delete(job.id)) { finishedRefresh = true; finishedSkipped += (job.refresh && job.refresh.skipped) || 0; } }
                if (job.operation === 'analysis' && terminal && (wasActive.has(job.id) || (before && !terminalJob(before)))) finishedAnalysis = true;
                state.seenJobs.set(job.id, job.status);
            }
            if (jobs.some(j => !terminalJob(j.status))) delay = 2500;
            renderActivity(); paintStatuses(); renderSelection();
            if (state.item && (openJob || activeJobFor(state.item.id))) renderOutcome();
            if (finishedRefresh) { await loadLibrary(); message(finishedSkipped ? `Library refresh finished. ${plural(finishedSkipped, 'episode')} could not be read; see Activity for which.` : 'Library refresh finished.'); }
            else if (finishedAnalysis) {
                await reloadLoaded();
                if (openJob && state.item?.id === checkedEpisode && !activeJobFor(checkedEpisode)) {
                    if (state.dirty) message('A new analysis finished for the open episode. Save or discard your changes to see it.');
                    else await openItem(state.item, true);
                }
                message('Analysis finished. See each episode for what was found.');
            }
        } catch (error) { if (!state.jobs.length) { $('rpLibraryActivity').hidden = false; $('rpActivityStatus').textContent = 'Unavailable'; $('rpActivityError').textContent = error.message; $('rpActivityError').hidden = false; } }
        queueTimer = setTimeout(loadQueue, document.hidden ? 10000 : delay);
    }

    /* ── refresh ────────────────────────────────────────────────────────────────────────────────────────── */
    async function startRefresh() {
        const form = $('rpRefreshForm'), select = $('rpLibraryChoice');
        try {
            const libs = await loadLibraries();
            if (!libs.length) { form.hidden = false; select.replaceChildren(); select.disabled = true; $('rpRefreshState').textContent = 'No Plex library is connected yet. Add one under Settings, Connections.'; return; }
            select.disabled = false; select.replaceChildren(); libs.forEach((lib, i) => select.append(option(String(i), (lib.server_name ? lib.server_name + ' · ' : '') + lib.name)));
            if (libs.length === 1) return queueRefresh(libs[0]);
            $('rpRefreshState').textContent = ''; form.hidden = false; select.focus();
        } catch (error) { fail(error); }
    }
    async function queueRefresh(lib) {
        try {
            const job = await api('/api/reprise/refresh', { method: 'POST', body: { server_id: lib.server_id, library_id: String(lib.id) } });
            if (!job.id) throw new Error('The refresh response was incomplete.');
            activeRefreshes.add(job.id); $('rpRefreshForm').hidden = true; message(`Refreshing ${lib.name}. New episodes appear in the list when it finishes.`); await loadQueue();
        } catch (error) { fail(error); }
    }

    /* ── wiring ─────────────────────────────────────────────────────────────────────────────────────────── */
    for (const id of ['rpVideo', 'rpReferenceVideo']) $(id).addEventListener('seeked', () => { $(id).dataset.desired = String(fileTime($(id))); });
    for (const [audioId, videoId, buttonId, noteId] of [['rpVideoAudio', 'rpVideo', 'rpVideoPreview', 'rpVideoOrigin'], ['rpReferenceAudio', 'rpReferenceVideo', 'rpReferencePreview', 'rpReferenceOrigin']]) {
        $(audioId).addEventListener('change', () => {
            const video = $(videoId); video.dataset.desired = String(fileTime(video)); video.pause(); $(buttonId).hidden = !$(audioId).value || !video.dataset.mediaId;
            if (video.dataset.preview === 'true') { video.removeAttribute('src'); video.dataset.preview = 'false'; video.dataset.origin = '0'; video.load(); }
            $(noteId).textContent = $(audioId).value ? 'Create a preview to hear the selected audio track.' : 'Choose an audio track before creating a preview.';
        });
    }
    let searchTimer; $('rpSearch').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => loadLibrary(), 250); });
    $('rpShow').addEventListener('change', () => { $('rpSeason').value = ''; loadLibrary(); }); $('rpSeason').addEventListener('change', () => loadLibrary()); $('rpMore').addEventListener('click', () => loadLibrary(true));
    $('rpRefresh').addEventListener('click', () => { $('rpLibraryTools').open = false; startRefresh(); });
    $('rpRefreshCancel').addEventListener('click', () => { $('rpRefreshForm').hidden = true; $('rpLibraryTools').querySelector('summary').focus(); });
    $('rpRefreshForm').addEventListener('submit', async event => { event.preventDefault(); const lib = (state.libraries || [])[Number($('rpLibraryChoice').value)]; if (lib) await queueRefresh(lib); });
    $('rpAnalyze').addEventListener('click', () => analyze([...state.selected]));
    $('rpSelectClear').addEventListener('click', () => {
        state.selected.clear();
        document.querySelectorAll('.rp-episode input[type=checkbox]').forEach(box => { box.checked = false; });
        renderSelection(); ($('rpSelectAll').hidden ? $('rpLibraryTitle') : $('rpSelectAll')).focus();
    });
    $('rpAnalyzeNext').addEventListener('click', () => { if (state.item && (!state.dirty || confirm('Discard unsaved review changes and analyze again?'))) analyze([state.item.id], true); });
    $('rpAnalyzeOne').addEventListener('click', () => { if (state.item && (!state.dirty || confirm('Discard unsaved review changes and analyze again?'))) analyze([state.item.id]); });
    $('rpApproveConfident').addEventListener('click', approveConfident);
    $('rpSelectAll').addEventListener('click', () => {
        const pickable = state.items.filter(canSelect), all = pickable.every(i => state.selected.has(i.id));
        pickable.forEach(i => all ? state.selected.delete(i.id) : state.selected.add(i.id));
        document.querySelectorAll('.rp-episode input[type=checkbox]').forEach(box => { box.checked = state.selected.has(box.dataset.mediaId); });
        renderSelection();
    });
    $('rpMessageClose').addEventListener('click', () => message(''));
    $('rpOffListClear').addEventListener('click', clearFilters);
    function returnToLibrary() {
        if (state.dirty && !confirm('Discard unsaved review changes?')) return;
        const open = document.querySelector('.rp-episode-open[aria-current=true]');
        closeEpisode(); (open || $('rpLibraryTitle')).focus();
    }
    $('rpOffListClose').addEventListener('click', returnToLibrary); $('rpEpisodeBack').addEventListener('click', returnToLibrary);
    $('rpEpisodeStill').addEventListener('load', event => {
        const still = event.target;
        if (!still.hasAttribute('src') || !state.item) return;
        still.hidden = false; $('rpVideo').poster = still.currentSrc;
    });
    $('rpEpisodeStill').addEventListener('error', event => { event.target.hidden = true; });
    $('rpVideo').addEventListener('error', () => {
        if (!state.item) return;
        $('rpVideoError').hidden = false;
        $('rpVideoPreview').hidden = !$('rpVideoAudio').value && $('rpVideoAudioWrap').hidden;
    });
    $('rpReference').addEventListener('change', event => {
        const video = $('rpReferenceVideo');
        if (!event.target.value) { ++referenceRequest; $('rpReferenceAudio').replaceChildren(option('', 'Select audio')); $('rpReferenceAudio').disabled = true; $('rpReferencePreview').hidden = true; video.pause(); video.hidden = true; video.dataset.mediaId = ''; video.removeAttribute('src'); video.load(); $('rpReferenceState').textContent = 'Choose an episode to compare.'; return; }
        $('rpReferenceState').textContent = 'Times for this episode are shown on its own timeline.'; loadReference(event.target.value).catch(fail);
    });
    $('rpReferenceVideo').addEventListener('error', () => { $('rpReferenceState').textContent = "Your browser can't play this reference directly."; $('rpReferencePreview').hidden = false; });
    $('rpVideoPreview').addEventListener('click', () => makePreview($('rpVideo'), $('rpVideoAudio'), $('rpVideoPreview'), $('rpVideoOrigin')));
    $('rpReferencePreview').addEventListener('click', () => makePreview($('rpReferenceVideo'), $('rpReferenceAudio'), $('rpReferencePreview'), $('rpReferenceOrigin')));
    $('rpSave').addEventListener('click', saveReview);
    $('rpDiscard').addEventListener('click', () => { if (state.item && (!state.dirty || confirm('Discard unsaved review changes?'))) openItem(state.item, true); });
    function resetJump(message = '') {
        ++jumpAttempt;
        const video = $('rpJumpVideo');
        if (video.hasAttribute('src')) { video.pause(); video.removeAttribute('src'); video.load(); }
        video.hidden = true;
        if (jumpTrigger) { jumpTrigger.textContent = 'Play the jump'; jumpTrigger.setAttribute('aria-expanded', String(!!message)); }
        if (!message) jumpTrigger = null;
        $('rpJump').hidden = !message; $('rpJumpStatus').textContent = message;
    }
    function playJump(trigger, start, end) {
        const video = $('rpJumpVideo'), closing = jumpTrigger === trigger && video.hasAttribute('src');
        resetJump();
        if (closing || !state.item) return;
        const panel = $('rpJump'), status = $('rpJumpStatus'), duration = Number(state.result?.duration_ms || state.item.duration_ms);
        jumpTrigger = trigger; trigger.setAttribute('aria-expanded', 'true'); trigger.parentElement.after(panel); panel.hidden = false;
        if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end || end > duration) {
            return resetJump('Enter a start and end inside the episode to preview the jump.');
        }
        if (start === 0 && end >= duration) return resetJump('There’s no footage outside this skip to preview.');
        $('rpVideo').pause(); $('rpReferenceVideo').pause();
        status.textContent = 'Preparing preview…'; trigger.textContent = 'Close preview';
        const attempt = jumpAttempt;
        video.src = '/api/reprise/media/' + encodeURIComponent(state.item.id) + '/jump-preview?' + new URLSearchParams({ start_ms: start, end_ms: end });
        video.play().catch(error => {
            if (attempt !== jumpAttempt) return;
            if (error.name === 'NotAllowedError') { video.hidden = false; status.textContent = 'Use the video’s Play button.'; }
            else resetJump('Jump preview unavailable. You can still check or edit the times.');
        });
    }
    $('rpJumpVideo').addEventListener('playing', event => {
        if (!event.target.hasAttribute('src')) return;
        event.target.hidden = false; $('rpJumpStatus').textContent = '';
    });
    $('rpJumpVideo').addEventListener('error', event => {
        if (event.target.hasAttribute('src')) resetJump('Jump preview unavailable. You can still check or edit the times.');
    });
    for (const id of ['rpVideo', 'rpReferenceVideo']) $(id).addEventListener('play', () => { if (jumpTrigger) resetJump(); });
    $('rpAddKeep').addEventListener('click', () => {
        const duration = Number(state.result?.duration_ms || state.item?.duration_ms || 0), start = fileTime($('rpVideo'));
        state.edits.push({ kind: 'credits', action: 'keep', start_ms: start, end_ms: Math.min(duration || start + 1000, start + 1000), review_status: 'proposed', locked: true, origin: 'manual', reason: 'Protected by you' });
        state.dirty = true; renderReview();
    });
    /* Set a skip exactly: the owner's own span for the intro or credits. It joins the list as an unsaved section; Save review sends it. */
    function setExactBounds(kind) {
        const candidates = state.edits.filter(range => range.kind === kind && range.action === 'skip' && range.review_status !== 'rejected' && !isReplaced(range));
        const approved = candidates.filter(range => range.review_status === 'approved');
        const range = candidates.find(isOwnerSpan) || (approved.length === 1 ? approved[0] : candidates.length === 1 ? candidates[0] : null);
        $('rpSpanKind').value = kind; $('rpSpanStart').value = range?.start_ms ?? ''; $('rpSpanEnd').value = range?.end_ms ?? '';
    }
    function openExactEditor(kind = 'intro') {
        $('rpEditRanges').open = true; setExactBounds(kind); toggleSpanForm(true);
    }
    $('rpSetSkip').addEventListener('click', () => {
        if ($('rpSpanForm').hidden) openExactEditor();
        else { toggleSpanForm(false); $('rpSetSkip').focus(); }
    });
    $('rpSpanJump').addEventListener('click', event => playJump(event.currentTarget, $('rpSpanStart').valueAsNumber, $('rpSpanEnd').valueAsNumber));
    $('rpSpanKind').addEventListener('change', event => { if (jumpTrigger === $('rpSpanJump')) resetJump(); setExactBounds(event.target.value); });
    for (const id of ['rpSpanStart', 'rpSpanEnd']) $(id).addEventListener('input', () => { if (jumpTrigger === $('rpSpanJump')) resetJump(); });
    $('rpEditRanges').addEventListener('toggle', event => { if (!event.target.open && jumpTrigger === $('rpSpanJump')) resetJump(); });
    $('rpSpanCancel').addEventListener('click', () => { toggleSpanForm(false); $('rpSetSkip').focus(); });
    for (const [buttonId, fieldId] of [['rpSpanStartNow', 'rpSpanStart'], ['rpSpanEndNow', 'rpSpanEnd']]) $(buttonId).addEventListener('click', () => {
        $(fieldId).value = String(fileTime($('rpVideo'))); if (jumpTrigger === $('rpSpanJump')) resetJump();
    });
    $('rpSpanForm').addEventListener('submit', event => {
        event.preventDefault();
        const kind = $('rpSpanKind').value, start = Number($('rpSpanStart').value), end = Number($('rpSpanEnd').value), duration = Number(state.result?.duration_ms || state.item?.duration_ms || 0);
        if ($('rpSpanStart').value === '' || $('rpSpanEnd').value === '' || !Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= end || (duration && end > duration)) return message('The skip needs a start before its end, inside the episode.', true);
        state.edits = state.edits.filter(x => !(isOwnerSpan(x) && x.kind === kind)); /* one exact skip per type: the new one replaces the earlier */
        state.edits.push({ kind, action: 'skip', start_ms: start, end_ms: end, review_status: 'approved', locked: true, origin: 'owner', reason_code: 'owner_span', reason: 'Set by you' });
        state.dirty = true; toggleSpanForm(false); renderReview(); $('rpSetSkip').focus();
    });
    window.addEventListener('beforeunload', event => { if (state.dirty) { event.preventDefault(); event.returnValue = ''; } });
    /* How analysis decodes video (GPU or CPU): reported by the same settings payload as the Plex switch. */
    let hardwareTimer = null;
    function renderHardware() {
        const a = state.settings && state.settings.acceleration, box = $('rpHardware'); box.hidden = !a; if (!a) return;
        $('rpHardwareLabel').textContent = 'Analysis uses ' + a.label + '.';
        const toggle = $('rpHardwareToggle'); toggle.hidden = typeof a.enabled !== 'boolean'; toggle.textContent = a.enabled ? 'Use CPU only' : 'Use GPU when available';
        clearTimeout(hardwareTimer);
        if (/^CPU \(checking/i.test(a.label)) hardwareTimer = setTimeout(() => { api('/api/reprise/settings').then(s => { state.settings = s; renderHardware(); }).catch(() => {}); }, 5000);
    }
    $('rpHardwareToggle').addEventListener('click', async () => {
        const current = state.settings && state.settings.acceleration; if (!current) return;
        try { state.settings = await api('/api/reprise/settings', { method: 'PATCH', body: { gpu_decode: !current.enabled } }); renderHardware(); message(current.enabled ? 'Analysis will use the CPU only.' : 'Analysis will use a GPU when one is available.'); }
        catch (error) { fail(error); }
    });
    /* The most video memory the GPU comparison may hold at once (the card is shared, so Reprise also leaves 1 GB of it free). */
    function renderVram() {
        const s = state.settings, c = s && s.acceleration && s.acceleration.compare, wrap = $('rpVramWrap'), select = $('rpVram');
        wrap.hidden = !(c && c.enabled && s.acceleration.enabled); if (wrap.hidden) return;
        const sizes = [512, 1024, 2048, 4096, 8192]; if (!sizes.includes(s.gpu_vram_cap_mb)) sizes.push(s.gpu_vram_cap_mb);
        select.replaceChildren(...sizes.sort((a, b) => a - b).map(mb => option(String(mb), mb >= 1024 ? (mb / 1024) + ' GB' : mb + ' MB')));
        select.value = String(s.gpu_vram_cap_mb);
    }
    $('rpVram').addEventListener('change', async event => {
        const select = event.target; select.disabled = true;
        try { state.settings = await api('/api/reprise/settings', { method: 'PATCH', body: { gpu_vram_cap_mb: Number(select.value) } }); message('Comparisons may use up to ' + select.selectedOptions[0].textContent + ' of the GPU\'s memory.'); }
        catch (error) { fail(error); }
        finally { select.disabled = false; renderVram(); }
    });
    /* Whether analysis may ask public databases (IntroDB, SkipDB) where an episode's intro and credits are. */
    function renderOnline() {
        const on = state.settings && state.settings.online_lookups, box = $('rpOnline'); box.hidden = typeof on !== 'boolean'; if (box.hidden) return;
        $('rpOnlineToggle').checked = on;
    }
    $('rpOnlineToggle').addEventListener('change', async event => {
        const toggle = event.target, wanted = toggle.checked; toggle.disabled = true;
        try { state.settings = await api('/api/reprise/settings', { method: 'PATCH', body: { online_lookups: wanted } }); message(wanted ? 'Intro times will be looked up online.' : 'Intro times will no longer be looked up online.'); }
        catch (error) { fail(error); }
        finally { toggle.disabled = false; renderOnline(); }
    });
    /* The optional local vision model check: a switch, and (while it is on) the address and model to use. */
    function renderVision() {
        const v = state.settings && state.settings.local_vision, box = $('rpVision'); box.hidden = !v; if (box.hidden) return;
        $('rpVisionToggle').checked = v.enabled; $('rpVisionFields').hidden = !v.enabled;
        if (document.activeElement !== $('rpVisionUrl')) $('rpVisionUrl').value = v.base_url;
        if (document.activeElement !== $('rpVisionModel')) $('rpVisionModel').value = v.model;
    }
    async function saveVision(change, done) {
        try { state.settings = await api('/api/reprise/settings', { method: 'PATCH', body: { local_vision: change } }); message(done); }
        catch (error) { fail(error); }
        finally { renderVision(); }
    }
    $('rpVisionToggle').addEventListener('change', event => saveVision({ enabled: event.target.checked }, event.target.checked ? 'An AI model will check intros and credits Reprise could not confirm.' : 'The AI model check is off.'));
    $('rpVisionSave').addEventListener('click', () => saveVision({ base_url: $('rpVisionUrl').value, model: $('rpVisionModel').value }, 'Saved.'));
    const renderSettings = () => { renderHardware(); renderVram(); renderOnline(); renderVision(); };
    window.addEventListener('rp:settings', event => { state.settings = event.detail; renderSettings(); if (state.result) renderPublication(); });

    api('/api/reprise/settings').then(settings => { state.settings = settings; renderSettings(); if (state.result) { renderPublication(); loadHistory(state.item.id, reviewRequest); } }).catch(() => { /* the shell chip reports it */ });
    const initialSearch = new URLSearchParams(location.search).get('search'); if (initialSearch) $('rpSearch').value = initialSearch.slice(0, 200);
    /* The Plex report links here as /reprise?show=…&season=…&open=<episode id>: show that season, then open that episode's review. */
    const link = new URLSearchParams(location.search), linkedOpen = (link.get('open') || '').slice(0, 100);
    function seedFilter(select, value, label) { if (value) { select.append(option(value, label)); select.value = value; } }
    seedFilter($('rpShow'), (link.get('show') || '').slice(0, 200), (link.get('show') || '').slice(0, 200));
    seedFilter($('rpSeason'), /^\d{1,4}$/.test(link.get('season') || '') ? link.get('season') : '', `Season ${link.get('season')}`);
    loadLibrary().then(async () => {
        if (!linkedOpen) return;
        let item = state.items.find(i => i.id === linkedOpen);
        while (!item && state.cursor) {
            const cursor = state.cursor;
            await loadLibrary(true);
            item = state.items.find(i => i.id === linkedOpen);
            if (cursor === state.cursor) break;
        }
        if (!item) { message('That episode is not in the library list any more.', true); return; }
        if (await openItem(item) && location.hash === '#fix') {
            if ($('rpEditRanges').hidden) return;
            openExactEditor(link.get('kind') === 'credits' ? 'credits' : 'intro');
        }
    });
    loadQueue();
    /* The Setup guide's "Refresh the library" button links to /reprise?refresh=1: behave as if Refresh library was pressed, once, then drop the parameter. */
    const launch = new URLSearchParams(location.search);
    if (launch.get('refresh') === '1') {
        launch.delete('refresh');
        const rest = launch.toString();
        history.replaceState(null, '', location.pathname + (rest ? '?' + rest : '') + location.hash);
        startRefresh();
    }
})();
