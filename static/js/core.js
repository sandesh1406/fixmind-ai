/* FixMind AI - shared front-end core: API helper, state polling, alert cards, voice alerts. */
(function () {
  'use strict';
  const FM = (window.FM = { state: null, listeners: [], COLORS: ['#1f6f8b', '#6a4c93', '#00897b', '#8d6e63', '#546e7a'] });
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  FM.esc = esc;
  FM.fmt = (n, d = 1) => (n == null || isNaN(n) ? '–' : Number(n).toFixed(d));
  FM.pct = (n) => (n == null || isNaN(n) ? '–' : (n * 100).toFixed(0) + '%');
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* storage blocked */ } },
  };

  FM.api = async function (path, opts = {}) {
    const o = Object.assign({ headers: {} }, opts);
    if (o.json !== undefined) { o.method = o.method || 'POST'; o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(o.json); delete o.json; }
    const method = (o.method || 'GET').toUpperCase();
    if (!['GET', 'HEAD', 'OPTIONS', 'TRACE'].includes(method)) {
      const tok = document.querySelector('meta[name="csrf-token"]');
      if (tok && tok.content) o.headers['X-CSRF-Token'] = tok.content;
    }
    let res;
    try { res = await fetch(path, o); } catch (e) { throw new Error('Cannot reach the FixMind server. Is it running?'); }
    if (res.status === 401) { location.href = '/login'; throw new Error('Session expired. Please sign in.'); }
    let data = null;
    try { data = await res.json(); } catch (e) { /* not json (file download) */ }
    if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
    return data;
  };

  FM.toast = function (msg, kind = 'info') {
    let box = document.getElementById('toasts');
    if (!box) { box = document.createElement('div'); box.id = 'toasts'; box.style.cssText = 'position:fixed;top:70px;right:16px;z-index:1080;display:flex;flex-direction:column;gap:8px;max-width:380px'; document.body.appendChild(box); }
    const t = document.createElement('div');
    t.className = 'banner ' + (kind === 'error' ? 'err' : 'info'); t.style.margin = 0; t.setAttribute('role', 'status');
    t.textContent = msg; box.appendChild(t); setTimeout(() => t.remove(), kind === 'error' ? 7000 : 3500);
  };
  FM.guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { FM.toast(e.message, 'error'); } };

  FM.onState = (fn) => { FM.listeners.push(fn); if (FM.state) fn(FM.state); };
  FM.chart = function (el, cfg) {
    if (!window.Chart) { el.parentElement.innerHTML = '<div class="text-muted small p-3">Chart library failed to load (check internet connection).</div>'; return null; }
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily; Chart.defaults.font.size = 11;
    cfg.options = Object.assign({ responsive: true, maintainAspectRatio: false, animation: false }, cfg.options || {});
    return new Chart(el, cfg);
  };

  // ---------- severity vocabulary (warnings vs predicted failures are worded differently on purpose) ----------
  const SEV = {
    critical: { pill: 'CRITICAL', meaning: 'Failure predicted by the ML model' },
    high: { pill: 'HIGH RISK', meaning: 'Failure probability is high (not yet predicted as a failure)' },
    warning: { pill: 'WARNING', meaning: 'Abnormal reading or rising risk. This is not a predicted failure' },
  };
  FM.SEV = SEV;
  const LEVEL_LABEL = { normal: 'Normal', warning: 'Warning', high: 'High risk', critical: 'Failure predicted' };
  FM.levelPill = (lvl) => `<span class="pill ${lvl}">${LEVEL_LABEL[lvl] || lvl}</span>`;
  FM.tower = (lvl) => `<div class="tower s-${lvl || 'off'}" aria-hidden="true"><i class="r"></i><i class="a"></i><i class="g"></i></div>`;

  FM.alertCard = function (a, opts = {}) {
    const r = a.last_readings && a.last_readings.rpm !== undefined ? a.last_readings : a.readings || {};
    const sev = SEV[a.severity] || SEV.warning;
    const open = a.status === 'active' || a.status === 'acknowledged';
    const chips = [['Air temp', FM.fmt(r.air_temp_k, 1) + ' K'], ['Process temp', FM.fmt(r.process_temp_k, 1) + ' K'], ['Speed', FM.fmt(r.rpm, 0) + ' rpm'],
      ['Torque', FM.fmt(r.torque_nm, 1) + ' Nm'], ['Tool wear', FM.fmt(r.tool_wear_min, 0) + ' min']]
      .map(([l, v]) => `<div class="ro"><div class="v">${v}</div><div class="l">${l}</div></div>`).join('');
    const voice = a.voice_message
      ? `<div class="voice"><b>Voice message</b><span class="src">${a.message_source === 'gemini' ? 'Gemini AI' : 'Template'}</span><br>${esc(a.voice_message)}</div>`
      : `<div class="voice">Voice message is being generated…</div>`;
    const btns = open
      ? `${a.status === 'active' ? `<button class="btn btn-sm btn-outline-dark" data-alert-act="ack" data-id="${a.id}">Acknowledge</button>` : '<span class="pill muted align-self-center">Acknowledged</span>'}
         <button class="btn btn-sm btn-dark" data-alert-act="resolve" data-id="${a.id}">Mark resolved</button>` : '';
    return `<article class="alert-card ${a.severity} ${a.status === 'acknowledged' ? 'acked' : ''}" data-alert="${a.id}">
      <div class="d-flex flex-wrap align-items-center gap-2"><span class="pill ${a.severity}">${sev.pill}</span><span class="meaning">${sev.meaning}</span>
        <span class="ms-auto small text-muted">${esc(a.first_seen)}${open ? '' : ' · ' + esc(a.status)}</span></div>
      <h3>${esc(a.machine_id)} · ${esc(a.machine_name)} <span class="badge text-bg-light border">Simulated</span></h3>
      <div><b>Detected fault:</b> ${esc(a.fault_type)} (${esc(a.fault_code)}) · <b>ML failure probability:</b> ${FM.pct(a.failure_prob)}
        <span class="occ-note">${a.occurrences > 1 ? ` · <span class="text-muted">seen ${a.occurrences} times, no duplicate alerts raised</span>` : ''}</span></div>
      <div class="alert-grid">${chips}</div>
      <div class="action"><b>Recommended action:</b> ${esc(a.recommended_action)}</div>
      ${opts.noVoice ? '' : voice}
      <div class="btns">${btns}
        <a class="btn btn-sm btn-fm" href="/assistant?alert=${a.id}">Ask AI to explain</a>
        ${a.voice_message ? `<button class="btn btn-sm btn-outline-secondary" data-alert-act="speak" data-id="${a.id}" data-sev="${a.severity}" data-msg="${esc(a.voice_message)}">Replay voice</button>` : ''}</div>
    </article>`;
  };

  FM.renderAlerts = function (container, alerts, emptyHtml, opts = {}) {
    if (!container) return;
    const sig = alerts.map((a) => [a.id, a.status, a.severity, a.fault_code, a.occurrences, a.message_source, a.voice_message || '', a.failure_prob.toFixed(3)].join(':')).join('|');
    if (container.dataset.alertSig === sig) return;
    const idSig = alerts.map((a) => [a.id, a.status, a.severity, a.fault_code, a.message_source].join(':')).join('|');
    if (container.dataset.alertIdSig === idSig && alerts.length) {
      alerts.forEach((a) => {
        const card = container.querySelector(`[data-alert="${a.id}"]`);
        if (!card) return;
        const occ = card.querySelector('.occ-note');
        if (occ) occ.innerHTML = a.occurrences > 1 ? ` · <span class="text-muted">seen ${a.occurrences} times, no duplicate alerts raised</span>` : '';
      });
      container.dataset.alertSig = sig;
      return;
    }
    container.dataset.alertSig = sig;
    container.dataset.alertIdSig = idSig;
    container.innerHTML = alerts.length ? alerts.map((a) => FM.alertCard(a, opts)).join('') : emptyHtml;
  };

  document.addEventListener('click', FM.guard(async (ev) => {
    const b = ev.target.closest('[data-alert-act]');
    if (!b) return;
    const act = b.dataset.alertAct;
    if (act === 'speak') { FM.voice.say(b.dataset.msg, b.dataset.sev, b.dataset.id); return; }
    b.disabled = true;
    await FM.api(`/api/alerts/${b.dataset.id}/${act === 'ack' ? 'acknowledge' : 'resolve'}`, { method: 'POST' });
    FM.toast(act === 'ack' ? 'Alert acknowledged' : 'Alert marked as resolved');
    FM.refresh();
    document.dispatchEvent(new CustomEvent('fm:alert-changed'));
  }));

  // ---------- simulation controls ----------
  document.addEventListener('click', FM.guard(async (ev) => {
    const b = ev.target.closest('[data-sim]');
    if (!b) return;
    const a = b.dataset.sim;
    if (a === 'reset' && !confirm('Reset the simulation? Readings restart and open alerts are closed. Stored history is kept.')) return;
    await FM.api(`/api/sim/${a}`, { method: 'POST' });
    FM.toast(a === 'start' ? 'Simulation started (simulated data)' : a === 'stop' ? 'Simulation stopped' : 'Simulation reset');
    FM.refresh();
  }));
  document.addEventListener('change', FM.guard(async (ev) => {
    if (ev.target.matches('[data-sim-interval]')) await FM.api('/api/sim/settings', { json: { interval: parseFloat(ev.target.value) } });
    if (ev.target.matches('[data-sim-auto]')) await FM.api('/api/sim/settings', { json: { auto_faults: ev.target.checked } });
  }));

  // ---------- polling ----------
  let seenAlerts = null;
  function chrome(s) {
    const sim = s.sim;
    document.querySelectorAll('[data-sim-dot]').forEach((e) => e.classList.toggle('run', sim.running));
    document.querySelectorAll('[data-sim-label]').forEach((e) => (e.textContent = sim.running ? `Simulation running · tick ${sim.tick}` : sim.tick ? `Simulation stopped · tick ${sim.tick}` : 'Simulation not started'));
    document.querySelectorAll('[data-sim-start]').forEach((e) => (e.disabled = sim.running));
    document.querySelectorAll('[data-sim-stop]').forEach((e) => (e.disabled = !sim.running));
    const iv = document.querySelector('[data-sim-interval]'); if (iv && document.activeElement !== iv) iv.value = String(sim.interval);
    const au = document.querySelector('[data-sim-auto]'); if (au) au.checked = sim.auto_faults;
    const n = s.counts.critical + s.counts.high + s.counts.warning;
    const badge = document.getElementById('alert-badge');
    if (badge) { badge.textContent = n; badge.classList.toggle('on', n > 0); badge.style.background = s.counts.critical ? 'var(--stop)' : s.counts.high ? 'var(--high)' : 'var(--caution)'; }
    const banner = document.getElementById('conn-banner');
    if (banner) { if (sim.error) { banner.className = 'banner err'; banner.textContent = 'Database problem: ' + sim.error; banner.hidden = false; } else banner.hidden = true; }
  }
  FM.refresh = async function () {
    try {
      const s = await FM.api('/api/state');
      FM.state = s;
      chrome(s);
      const ids = new Set(s.active_alerts.map((a) => a.id));
      if (seenAlerts === null) seenAlerts = ids;
      else s.active_alerts.forEach((a) => { if (!seenAlerts.has(a.id)) { seenAlerts.add(a.id); if (a.severity === 'critical') FM.voice.beep(); } });
      FM.listeners.forEach((fn) => { try { fn(s); } catch (e) { console.error(e); } });
      await FM.voice.poll();
    } catch (e) {
      const banner = document.getElementById('conn-banner');
      if (banner) { banner.className = 'banner err'; banner.textContent = e.message; banner.hidden = false; }
    }
  };
  FM.startPolling = function () { FM.refresh(); setInterval(FM.refresh, 1500); };

  // ---------- voice alerts (browser SpeechSynthesis) ----------
  FM.voice = (function () {
    const KEY = 'fixmind.voice.v1', CUR = 'fixmind.voice.cursor';
    const supported = 'speechSynthesis' in window && 'SpeechSynthesisUtterance' in window;
    const cfg = Object.assign({ enabled: false, volume: 1, voiceURI: '', sound: false, warning: true, high: true, critical: true }, store.get(KEY, {}));
    let last = store.get(KEY + '.last', null), queue = [], busy = false, voices = [], audio = null, blockedItem = null, cursor = store.get(CUR, null), capTimer = null;
    const save = () => store.set(KEY, cfg);
    const RANK = { critical: 3, high: 2, warning: 1 };

    function loadVoices() {
      if (!supported) return;
      voices = speechSynthesis.getVoices().slice().sort((a, b) => (/^en/i.test(b.lang) - /^en/i.test(a.lang)) || a.name.localeCompare(b.name));
      if (!cfg.voiceURI && voices.length) { const pick = voices.find((v) => /^en-(IN|GB|US)/i.test(v.lang)) || voices.find((v) => /^en/i.test(v.lang)) || voices[0]; cfg.voiceURI = pick.voiceURI; }
      document.querySelectorAll('[data-voice="select"]').forEach((sel) => {
        sel.innerHTML = voices.length ? voices.map((v) => `<option value="${esc(v.voiceURI)}">${esc(v.name)} (${esc(v.lang)})</option>`).join('') : '<option value="">Browser default voice</option>';
        sel.value = cfg.voiceURI;
      });
    }
    function sync() {
      document.querySelectorAll('[data-voice="toggle"]').forEach((b) => { b.textContent = cfg.enabled ? 'Disable voice alerts' : 'Enable voice alerts'; b.classList.toggle('btn-fm', !cfg.enabled); b.classList.toggle('btn-outline-dark', cfg.enabled); b.setAttribute('aria-pressed', cfg.enabled); b.disabled = !supported; });
      document.querySelectorAll('[data-voice="status"]').forEach((e) => (e.innerHTML = !supported ? '<span class="pill muted">Speech not supported</span>' : cfg.enabled ? '<span class="pill normal">Voice on</span>' : '<span class="pill muted">Voice off</span>'));
      document.querySelectorAll('[data-voice="volume"]').forEach((e) => { e.value = cfg.volume; e.disabled = !supported; });
      document.querySelectorAll('[data-voice="select"],[data-voice="test"]').forEach((e) => (e.disabled = !supported));
      document.querySelectorAll('[data-voice="sound"]').forEach((e) => (e.checked = cfg.sound));
      ['warning', 'high', 'critical'].forEach((l) => document.querySelectorAll(`[data-voice="lvl-${l}"]`).forEach((e) => (e.checked = cfg[l])));
      document.querySelectorAll('[data-voice="replay"]').forEach((b) => (b.disabled = !last));
      document.querySelectorAll('[data-voice="notice"]').forEach((e) => { e.hidden = supported; e.textContent = supported ? '' : 'This browser does not support speech synthesis. Alerts still appear on screen as text.'; });
      document.querySelectorAll('[data-voice="last"]').forEach((e) => (e.innerHTML = last ? `<span class="pill ${last.severity}">${esc((SEV[last.severity] || {}).pill || '')}</span> ${esc(last.message)}` : '<span class="text-muted">No alert announced yet.</span>'));
    }
    function caption(item) {
      let c = document.getElementById('voice-caption');
      if (!c) { c = document.createElement('div'); c.id = 'voice-caption'; c.className = 'voice-caption'; c.setAttribute('role', 'status'); c.setAttribute('aria-live', 'polite'); document.body.appendChild(c); }
      c.className = `voice-caption show ${item.severity}`;
      c.innerHTML = `<button aria-label="Close" onclick="this.parentElement.classList.remove('show')">×</button><div class="t">${item.id ? 'Voice alert · ' + esc((SEV[item.severity] || {}).pill || '') : 'Voice test'} · ${supported ? 'spoken' : 'text only'}</div>${esc(item.message)}`;
      clearTimeout(capTimer); capTimer = setTimeout(() => c.classList.remove('show'), 14000 + item.message.length * 40);
    }
    function showHint(on) {
      let h = document.getElementById('voice-hint');
      if (!on) { if (h) h.remove(); return; }
      if (h) return;
      h = document.createElement('div'); h.id = 'voice-hint'; h.className = 'banner info voice-hint';
      h.textContent = 'Voice alerts are on, but the browser needs a click on this page before it will play audio. Click anywhere to allow it.'; document.body.appendChild(h);
    }
    function needsGesture() { return supported && cfg.enabled && navigator.userActivation && !navigator.userActivation.hasBeenActive; }
    function unlock() {
      document.removeEventListener('pointerdown', unlock, true); document.removeEventListener('keydown', unlock, true);
      showHint(false);
      try { speechSynthesis.speak(Object.assign(new SpeechSynthesisUtterance(' '), { volume: 0 })); } catch (e) { /* ignore */ }
      if (blockedItem) { const it = blockedItem; blockedItem = null; enqueue(it, true); }
    }
    function waitForGesture() { showHint(true); document.addEventListener('pointerdown', unlock, true); document.addEventListener('keydown', unlock, true); }

    function next() {
      busy = false;
      if (!queue.length) return;
      queue.sort((a, b) => RANK[b.severity] - RANK[a.severity] || a.id - b.id);
      run(queue.shift());
    }
    function run(item) {
      busy = true; if (item.id) { last = { id: item.id, severity: item.severity, message: item.message }; store.set(KEY + '.last', last); }
      sync(); caption(item);
      if (!supported) { busy = false; return; }
      const u = new SpeechSynthesisUtterance(item.message);
      const v = voices.find((x) => x.voiceURI === cfg.voiceURI);
      if (v) { u.voice = v; u.lang = v.lang; } else u.lang = 'en-US';
      u.volume = cfg.volume; u.rate = 1; u.pitch = item.severity === 'critical' ? 1.05 : 1;
      u.onend = next;
      u.onerror = (e) => { if (e.error === 'not-allowed') { blockedItem = item; busy = false; waitForGesture(); } else if (e.error !== 'canceled' && e.error !== 'interrupted') { FM.toast('Voice playback failed: ' + e.error, 'error'); next(); } };
      try { speechSynthesis.speak(u); } catch (e) { FM.toast('Voice playback failed: ' + e.message, 'error'); busy = false; }
    }
    function enqueue(item, force) {
      if (!force && !(cfg.enabled && cfg[item.severity])) return;
      if (needsGesture()) { blockedItem = item; waitForGesture(); caption(item); return; }
      if (item.severity === 'critical' && supported) { try { speechSynthesis.cancel(); } catch (e) { /* ignore */ } queue = queue.filter((q) => q.severity === 'critical'); busy = false; }
      queue.push(item);
      if (!busy) next();
    }

    async function poll() {
      try {
        if (cursor === null) { const r = await FM.api('/api/alerts/voice?after=0'); cursor = r.max_id; store.set(CUR, cursor); return; }  // do not replay history on first visit
        const r = await FM.api('/api/alerts/voice?after=' + cursor);
        if (r.max_id < cursor) cursor = r.max_id; else cursor = r.cursor;
        store.set(CUR, cursor);
        r.alerts.forEach((a) => enqueue({ id: a.id, severity: a.severity, message: a.voice_message }));
      } catch (e) { /* transient; next poll retries */ }
    }
    function beep() {
      if (!cfg.sound) return;
      try {
        audio = audio || new (window.AudioContext || window.webkitAudioContext)();
        if (audio.state === 'suspended') audio.resume();
        [0, 0.28, 0.56].forEach((d) => { const o = audio.createOscillator(), g = audio.createGain(); o.type = 'square'; o.frequency.value = d === 0.28 ? 660 : 880; g.gain.value = 0.08 * cfg.volume; o.connect(g); g.connect(audio.destination); o.start(audio.currentTime + d); o.stop(audio.currentTime + d + 0.2); });
      } catch (e) { /* audio blocked or unsupported */ }
    }
    function say(message, severity, id) { if (!message) return; if (!supported) { caption({ message, severity: severity || 'warning' }); return; } if (needsGesture()) { /* a click just happened on this page, so activation exists */ } enqueue({ id: Number(id) || 0, severity: severity || 'warning', message }, true); }

    document.addEventListener('click', (ev) => {
      const t = ev.target.closest('[data-voice]'); if (!t) return;
      const k = t.dataset.voice;
      if (k === 'toggle') {
        cfg.enabled = !cfg.enabled; save();
        if (cfg.enabled) { say('Voice alerts enabled. These alerts are generated from simulated machine data.', 'warning', 0); }
        else { try { speechSynthesis.cancel(); } catch (e) { /* ignore */ } queue = []; busy = false; }
        sync();
      } else if (k === 'replay') { if (last) say(last.message, last.severity, last.id); else FM.toast('No alert has been announced yet'); }
      else if (k === 'test') say('Attention! A critical fault has been detected in Hydraulic Press, Machine MCH-003. The process temperature is abnormally high. Please inspect the cooling system immediately.', 'critical', 0);
    });
    document.addEventListener('input', (ev) => { const t = ev.target; if (t.matches('[data-voice="volume"]')) { cfg.volume = parseFloat(t.value); save(); sync(); } });
    document.addEventListener('change', (ev) => {
      const t = ev.target; if (!t.dataset || !t.dataset.voice) return;
      const k = t.dataset.voice;
      if (k === 'select') { cfg.voiceURI = t.value; save(); } else if (k === 'sound') { cfg.sound = t.checked; save(); if (cfg.sound) beep(); }
      else if (k.startsWith('lvl-')) { cfg[k.slice(4)] = t.checked; save(); }
      sync();
    });
    if (supported) { loadVoices(); speechSynthesis.addEventListener('voiceschanged', loadVoices); setTimeout(loadVoices, 800); }
    document.addEventListener('DOMContentLoaded', () => { loadVoices(); sync(); if (needsGesture()) waitForGesture(); });
    return { say, beep, poll, supported, get last() { return last; } };
  })();

  // ---------- mobile sidebar navigation ----------
  document.addEventListener('DOMContentLoaded', () => {
    const side = document.getElementById('side');
    const backdrop = document.getElementById('side-backdrop');
    const menuBtn = document.getElementById('menu-btn');
    const closeBtn = document.getElementById('side-close');
    function setNav(open) {
      if (!side) return;
      side.classList.toggle('open', open);
      if (backdrop) backdrop.classList.toggle('show', open);
      if (menuBtn) menuBtn.setAttribute('aria-expanded', String(open));
    }
    if (menuBtn) menuBtn.addEventListener('click', () => setNav(!side.classList.contains('open')));
    if (closeBtn) closeBtn.addEventListener('click', () => setNav(false));
    if (backdrop) backdrop.addEventListener('click', () => setNav(false));
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && side && side.classList.contains('open')) setNav(false); });
  });
})();
