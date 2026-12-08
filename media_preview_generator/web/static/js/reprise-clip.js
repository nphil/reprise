/* A review edge and its short, seekable local video. All edits stay on the page until approval. */
(function () {
  'use strict';
  const base = id => '/api/reprise/media/' + encodeURIComponent(id);
  const GRID = 4000, origin = t => Math.floor(Math.max(0, t - 3000) / GRID) * GRID;   // the strip's start, and the resume clip's
  /* "Skip starts here" plays from the proposed start itself and for at least 8 s after it, so a short video begins at
   * the start (a whole grid step at most before it) and lasts 12 s. "Playback resumes here" keeps its 2.5 s either side. */
  const PLAY_AFTER = 8000;
  const clipOf = side => side === 'start'
    ? { span: 12000, from: t => Math.floor(Math.max(0, t) / GRID) * GRID, query: '&length_ms=12000' }
    : { span: 10000, from: origin, query: '' };
  const frameUrl = (id, t) => base(id) + '/frame?t_ms=' + t + '&w=480';
  const videoUrl = (id, t, side) => base(id) + '/boundary?start_ms=' + clipOf(side).from(t) + clipOf(side).query;
  const frugal = () => Boolean(navigator.connection?.saveData);
  const prefetch = (id, t) => { const image = new Image(); image.src = frameUrl(id, t); };
  /* Ask for the short video of a skip that comes next, so the server has it ready; the answer itself is not kept. */
  const warm = (id, t, side) => {
    if (!frugal()) fetch(videoUrl(id, t, side), { priority: 'low' }).then(r => r.body?.cancel()).catch(() => {});
  };
  const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
  function fmt(ms) {
    const tenths = Math.round(ms / 100), seconds = Math.floor(tenths / 10);
    const clock = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60];
    if (!clock[0]) clock.shift();
    return clock.map((n, i) => i ? String(n).padStart(2, '0') : n).join(':') + (tenths % 10 ? '.' + tenths % 10 : '');
  }
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text) n.textContent = text;
    return n;
  };
  let playing = null;

  function create(host, opts) {
    const { mediaId: id, originalMs, durationMs, label } = opts;
    const clip = clipOf(opts.side);
    let edge = opts.edgeMs, lo = 0, hi = durationMs, win = -1, stripStart = -1;
    let timer, moveTimer, stripTimer, snapRequest, active = false, expanded = false, disposed = false;
    let from = 0, to = 0, lastEdge = edge, preloaded = -1;
    host.classList.add('lu-clip');
    const stage = el('div', 'lu-clip-stage');
    const still = el('img'); still.alt = ''; still.decoding = 'async';
    const video = el('video', 'lu-clip-video'); video.playsInline = true; video.preload = 'auto'; video.hidden = true;
    const trigger = el('button', 'lu-clip-play'); trigger.type = 'button';
    const disc = el('span'), glyph = el('i', 'bi bi-play-fill'); glyph.setAttribute('aria-hidden', 'true');
    disc.append(glyph); trigger.append(disc);
    const time = el('span', 'lu-clip-time'), status = el('span', 'lu-cap lu-muted');
    status.setAttribute('role', 'status');
    stage.append(still, video, trigger, time); host.append(stage, status);
    const editor = el('div', 'ap-edge-editor'), tools = el('div', 'lu-clip-tools');
    const strip = el('div', 'lu-strip');
    const pictures = el('div', 'lu-strip-img'), marker = el('i', 'lu-strip-edge'), scrub = el('input', 'lu-strip-seek');
    scrub.type = 'range'; scrub.step = '100'; scrub.setAttribute('aria-label', label + ': scrub nearby pictures');
    strip.append(pictures, marker, scrub);
    const fullLabel = el('label', 'ap-seek-anywhere', 'Seek anywhere in the episode');
    const whole = el('input'); whole.type = 'range'; whole.step = '100'; fullLabel.append(whole);
    const detail = el('div', 'ap-freeseek'); detail.hidden = true; detail.append(strip, fullLabel);
    const readout = el('span', 'lu-readout'); readout.setAttribute('aria-live', 'polite');
    const action = (text, name, cb) => {
      const b = el('button', 'lu-btn', text); b.type = 'button'; b.setAttribute('aria-label', name); b.title = name;
      b.addEventListener('click', cb); tools.append(b); return b;
    };
    for (const delta of [-2000, -500, 500, 2000]) {
      const sec = Math.abs(delta) / 1000;
      action((delta < 0 ? '−' : '+') + sec + ' s', `${label}: ${sec} seconds ${delta < 0 ? 'earlier' : 'later'}`, () => nudge(delta));
    }
    const cut = action('Next cut', label + ': snap to the next scene cut', snap);
    const reset = action('Reset', label + ': restore original time', () => setEdge(originalMs));
    tools.append(readout); editor.append(tools, detail); opts.controls.append(editor);
    let mode = 'still';
    function state(s) {
      mode = host.dataset.state = s;
      glyph.className = 'bi bi-' + (s === 'playing' ? 'pause-fill' : s === 'loading' ? 'arrow-repeat' : 'play-fill');
      trigger.setAttribute('aria-label', (s === 'still' ? 'Play around ' : 'Stop preview of ') + label.toLowerCase());
    }
    function paint() {
      time.textContent = fmt(edge);
      reset.hidden = edge === originalMs;
      readout.textContent = reset.hidden ? '' : fmt(edge) + ' · was ' + fmt(originalMs);
      whole.min = lo; whole.max = hi; whole.value = edge; whole.setAttribute('aria-valuetext', fmt(edge));
      scrub.setAttribute('aria-valuetext', fmt(edge));
    }
    function stop() {
      clearTimeout(timer); video.pause(); video.hidden = true; state('still');
      if (playing === api) playing = null;
    }
    function fail() {
      if (disposed) return;
      stop(); win = -1; still.src = frameUrl(id, edge);
      status.textContent = 'Video unavailable. Check the picture or tap Play to retry.';
    }
    function clock() { return win + video.currentTime * 1000; }
    function seek(ms) { video.currentTime = clamp((ms - win) / 1000, 0, Math.max(0, video.duration - 0.045)); }
    function load(at) {
      const wanted = clip.from(at);
      if (win !== wanted) {
        win = wanted; video.hidden = true; video.src = videoUrl(id, at, opts.side);
        video.load();
      }
    }
    function watch() { clearTimeout(timer); timer = setTimeout(fail, 18000); }
    function inspect() {
      if (disposed || mode !== 'still') return;
      if (win < 0 || edge < win || edge >= win + clip.span) load(edge);
      watch();
      if (video.readyState >= 1) seek(edge);
    }
    function play() {
      if (mode !== 'still') { stop(); paint(); inspect(); return; }
      if (playing && playing !== api) playing.pause();
      playing = api; status.textContent = '';
      const first = opts.side === 'start' ? edge : Math.max(0, edge - 2500);
      const last = Math.min(durationMs, edge + (opts.side === 'start' ? PLAY_AFTER : 2500));
      if (win < 0 || first < win || last > win + clip.span) load(edge);
      // The start plays on to the end of its short video (8 s or more after the start); the other edge stops 2.5 s after.
      from = Math.max(win, first); to = opts.side === 'start' ? Math.min(durationMs, win + clip.span) : last;
      state('loading'); watch();
      if (video.readyState >= 1) seek(from);
      video.play().catch(error => { if (!disposed && mode !== 'still' && error.name !== 'AbortError') fail(); });
    }
    video.addEventListener('loadedmetadata', () => { if (!disposed) seek(mode === 'still' ? edge : from); });
    video.addEventListener('seeked', () => {
      if (disposed || win < 0) return;
      if (mode === 'still') { clearTimeout(timer); video.hidden = false; status.textContent = ''; }
    });
    video.addEventListener('playing', () => {
      if (mode === 'still') return;
      state('playing'); clearTimeout(timer); video.hidden = false;
    });
    video.addEventListener('waiting', () => { if (mode !== 'still') watch(); });
    video.addEventListener('timeupdate', () => {
      if (mode !== 'playing') return;
      const before = clock() < edge;
      time.textContent = (opts.side === 'start' ? (before ? 'Keep' : 'Skip') : (before ? 'Skip' : 'Resume')) + ' · ' + fmt(clock());
      if (clock() >= to) { stop(); paint(); inspect(); }
    });
    video.addEventListener('ended', () => { if (mode !== 'still') { stop(); paint(); inspect(); } });
    video.addEventListener('error', fail); trigger.addEventListener('click', play);
    still.onerror = () => { if (!disposed && video.hidden) status.textContent = 'Picture unavailable. Try playing this edge.'; };
    function stripUrl(start) {
      const count = Math.min(6, Math.ceil((durationMs - start) / 2000));
      return base(id) + '/strip?start_ms=' + start + '&step_ms=2000&count=' + count + '&w=120';
    }
    function layoutStrip(recenter) {
      if (!active || !expanded) return;
      const start = recenter ? origin(edge) : stripStart;
      if (start !== stripStart) {
        stripStart = start; strip.dataset.state = 'loading';
        clearTimeout(stripTimer);
        stripTimer = setTimeout(() => { strip.dataset.state = 'failed'; }, 12000);
        pictures.style.backgroundImage = 'none';
        const img = new Image(), url = stripUrl(start);
        img.onload = () => {
          if (disposed || start !== stripStart) return;
          clearTimeout(stripTimer);
          pictures.style.backgroundImage = 'url(\"' + url + '\")'; strip.dataset.state = 'ready';
        };
        img.onerror = () => { if (!disposed && start === stripStart) { clearTimeout(stripTimer); strip.dataset.state = 'failed'; } };
        img.src = url;
      }
      scrub.min = start; scrub.max = Math.min(durationMs, start + 12000); scrub.value = edge;
      marker.style.left = clamp((edge - start) / Math.max(1, scrub.max - start) * 100, 0, 100) + '%';
      if (lastEdge !== edge) {
        const ahead = start + (edge > lastEdge ? 4000 : -4000);
        if (ahead >= 0 && ahead < durationMs && preloaded !== ahead) {
          preloaded = ahead; const img = new Image(); img.src = stripUrl(ahead);
        }
      }
    }
    function setEdge(value, recenter = true) {
      const next = clamp(Math.round(value), lo, hi);
      if (next === edge) return;
      stop(); lastEdge = edge; edge = next; paint();
      if (playing && playing !== api) playing.pause();
      status.textContent = ''; opts.onChange(); layoutStrip(recenter);
      clearTimeout(moveTimer);
      if (win >= 0 && video.readyState >= 1 && edge >= win && edge < win + clip.span) inspect();
      else moveTimer = setTimeout(() => { still.src = frameUrl(id, edge); inspect(); }, 90);
    }
    function nudge(delta) { setEdge(edge + delta); }
    scrub.oninput = () => setEdge(+scrub.value, false); scrub.onchange = () => layoutStrip(true);
    whole.oninput = () => { readout.textContent = fmt(+whole.value); };
    whole.onchange = () => setEdge(+whole.value);
    async function snap() {
      const at = edge, end = Math.min(hi, at + 5000);
      if (end <= at) { status.textContent = 'Already at the last available moment.'; return; }
      cut.disabled = true; status.textContent = 'Finding the next scene cut…';
      snapRequest = new AbortController(); const timeout = setTimeout(() => snapRequest.abort(), 10000);
      try {
        const res = await fetch(base(id) + '/cuts?start_ms=' + at + '&end_ms=' + end, { signal: snapRequest.signal });
        if (!res.ok) throw Error();
        const next = (await res.json()).cuts.find(t => t > at + 40 && t <= end);
        if (disposed || edge !== at) return;
        if (next != null) setEdge(next); else status.textContent = 'No cut in the next 5 seconds.';
      } catch (_) { if (!disposed && edge === at) status.textContent = 'Couldn’t find a cut. Try nudging instead.'; }
      finally { clearTimeout(timeout); cut.disabled = false; }
    }
    const api = {
      get edge() { return edge; }, toggle: play, nudge, snap,
      pause() { if (mode !== 'still') { stop(); paint(); inspect(); } },
      bounds(min, max) { lo = min; hi = max; whole.min = lo; whole.max = hi; },
      select(on) { active = on; editor.hidden = !on; layoutStrip(true); },
      edit(on) { expanded = on; detail.hidden = !on; layoutStrip(true); },
      destroy() {
        disposed = true; clearTimeout(moveTimer); clearTimeout(stripTimer); snapRequest?.abort(); stop();
        video.removeAttribute('src'); video.load(); editor.remove(); host.replaceChildren();
      },
    };
    // The picture comes first; the short video then loads behind it, so Play starts at once.
    if (!frugal()) still.addEventListener('load', inspect, { once: true });
    state('still'); paint(); still.src = frameUrl(id, edge); return api;
  }
  window.RepriseClip = { create, fmt, prefetch, warm, frameUrl };
})();
