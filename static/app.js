const HOLD_INTERVAL = 200;
const STATUS_INTERVAL = 1000;
const TOKEN_KEY = 'servo_token';
const LATCH_KEY = 'servo_latch';
const THEME_KEY = 'servo_theme';
const TARGET_KEY = 'arm_targeting';
const BASE_CH = 0;
const SHOULDER_CH = 1;

const statusEl = document.getElementById('status');
const gateEl = document.getElementById('gate');
const appEl = document.getElementById('app');
const hwBanner = document.getElementById('hwBanner');
const modeHint = document.getElementById('modeHint');
const toolbar = document.getElementById('toolbar');
const statusStrip = document.getElementById('statusStrip');

let token = sessionStorage.getItem(TOKEN_KEY) || '';
let latchMode = sessionStorage.getItem(LATCH_KEY) === '1';
let targetingOn = localStorage.getItem(TARGET_KEY) !== '0';
let state = null;
const active = {};
let statusTimer = null;
let baseHoldTimer = null;
let baseHoldDir = null;
const keysDown = new Set();

function setStatus(msg) { statusEl.textContent = msg || ''; }

function applyTheme(theme) {
  let value = theme || 'anduril';
  // Product HUD is Lattice/Anduril-dark; migrate legacy prefs that caused light boxed UI.
  if (value === 'system' || value === 'light' || value === 'dark') value = 'anduril';
  document.documentElement.dataset.theme = value;
  localStorage.setItem(THEME_KEY, value);
  const sel = document.getElementById('theme');
  if (sel) sel.value = value;
}

function updateModeHint() {
  modeHint.textContent = latchMode
    ? 'LOCK · tap L/R to spin base · U/D ±10°'
    : 'Hold ← → base · tap ↑ ↓ ±10° shoulder · Space stops base';
}

function headers(extra) {
  return Object.assign({
    'Content-Type': 'application/json',
    'X-Servo-Token': token,
  }, extra || {});
}

async function api(url, options) {
  const opts = options || {};
  const r = await fetch(url, {
    method: opts.method || 'GET',
    headers: headers(opts.headers),
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) {
    sessionStorage.removeItem(TOKEN_KEY);
    token = '';
    showGate('Wrong or missing token.');
    throw new Error('unauthorized');
  }
  if (data.hardware || data.running || data.camera || data.config) applyState(data);
  if (!r.ok) {
    const err = new Error(data.error || 'request failed');
    err.status = r.status;
    err.data = data;
    throw err;
  }
  return data;
}

function post(url, body) {
  return api(url, { method: 'POST', body: body || {} }).catch((err) => {
    if (err.message === 'unauthorized') return;
    setStatus(err.message || 'Request failed');
  });
}

function showGate(msg) {
  stopPolling();
  stopBaseHold();
  appEl.classList.remove('open');
  gateEl.classList.add('open');
  if (msg) setStatus(msg);
}

function showApp() {
  gateEl.classList.remove('open');
  appEl.classList.add('open');
  setStatus('');
  startPolling();
}

function stopPolling() {
  clearInterval(statusTimer);
  statusTimer = null;
}

function startPolling() {
  stopPolling();
  statusTimer = setInterval(() => {
    api('/api/status').catch(() => setStatus('Link degraded — hold-mode base stops automatically.'));
  }, STATUS_INTERVAL);
}

function activeChannels() {
  const fromState = state && (state.active_channels || (state.config && state.config.ui && state.config.ui.active_channels));
  if (Array.isArray(fromState) && fromState.length) return fromState.map(Number);
  return [BASE_CH, SHOULDER_CH];
}

function shoulderCfg() {
  return (state && state.config && state.config.channels && state.config.channels[String(SHOULDER_CH)]) || {};
}

function cameraStreamUrl() {
  return '/api/camera/stream?token=' + encodeURIComponent(token) + '&t=' + Date.now();
}

function renderHardware(hw) {
  if (!hw) return;
  if (hw.connected) {
    hwBanner.className = 'banner ok show';
    hwBanner.innerHTML = '<div><strong>PCA9685 ONLINE</strong>I2C ' + hw.address + '</div><button type="button" id="retryHw">RECHECK</button>';
  } else {
    const lost = hw.lost;
    hwBanner.className = 'banner ' + (lost ? 'danger' : 'warn') + ' show';
    hwBanner.innerHTML = '<div><strong>' + (lost ? 'PCA9685 LOST' : 'PCA9685 OFFLINE') + '</strong>'
      + (hw.error || '') + '</div><button type="button" id="retryHw">RETRY</button>';
  }
  const btn = document.getElementById('retryHw');
  if (btn) btn.onclick = () => post('/api/hardware/retry', {});
}

function renderCamera(cam) {
  const note = document.getElementById('cameraNote');
  const startBtn = document.getElementById('cameraStart');
  const stopBtn = document.getElementById('cameraStop');
  const snapBtn = document.getElementById('cameraSnap');
  const feed = document.getElementById('cameraFeed');
  const placeholder = document.getElementById('cameraPlaceholder');
  if (!cam) return;

  if (!cam.available) {
    if (note) note.textContent = (cam.error || 'NO SENSOR').toUpperCase().slice(0, 48);
    if (startBtn) startBtn.disabled = true;
    if (stopBtn) stopBtn.disabled = true;
    if (snapBtn) snapBtn.disabled = true;
    if (feed) { feed.removeAttribute('src'); feed.hidden = true; }
    if (placeholder) { placeholder.hidden = false; placeholder.textContent = 'NO SIGNAL'; }
    return;
  }

  if (note) {
    note.textContent = cam.streaming
      ? ('LIVE ' + ((cam.size && cam.size.join('×')) || '640×480'))
      : 'STANDBY';
  }
  if (snapBtn) snapBtn.disabled = false;
  if (cam.streaming) {
    if (startBtn) startBtn.disabled = true;
    if (stopBtn) stopBtn.disabled = false;
    if (feed && (!feed.src || feed.hidden)) {
      feed.hidden = false;
      if (placeholder) placeholder.hidden = true;
      feed.src = cameraStreamUrl();
    }
  } else {
    if (startBtn) startBtn.disabled = false;
    if (stopBtn) stopBtn.disabled = true;
    if (feed && feed.src) {
      feed.removeAttribute('src');
      feed.hidden = true;
    }
    if (placeholder) {
      placeholder.hidden = false;
      placeholder.textContent = 'NO SIGNAL';
    }
  }
}

function setTargeting(on, persist) {
  targetingOn = !!on;
  const el = document.getElementById('crosshair');
  if (el) el.classList.toggle('is-on', targetingOn);
  const toggle = document.getElementById('targetingToggle');
  if (toggle) toggle.checked = targetingOn;
  localStorage.setItem(TARGET_KEY, targetingOn ? '1' : '0');
  if (persist) post('/api/ui', { targeting: targetingOn });
}

function renderStatusStrip() {
  if (!state) return;
  const labels = (state.config && state.config.labels) || {};
  const parts = [];
  parts.push('<span class="pill ' + (state.hardware && state.hardware.connected ? 'on' : 'warn') + '">'
    + (state.hardware && state.hardware.connected ? 'BOARD OK' : 'DEMO') + '</span>');
  if (state.camera) {
    let camCls = 'pill';
    let camText = 'CAM OFF';
    if (!state.camera.available) { camCls += ' warn'; camText = 'CAM N/A'; }
    else if (state.camera.streaming) { camCls += ' on'; camText = 'CAM LIVE'; }
    parts.push('<span class="' + camCls + '">' + camText + '</span>');
  }
  activeChannels().forEach((ch) => {
    const run = state.running && state.running[String(ch)];
    const cfg = state.config.channels[String(ch)] || {};
    let text = (labels[String(ch)] || ('CH' + ch)).toUpperCase();
    let cls = 'pill';
    if (cfg.mode === 'positional') {
      text += ' ' + (cfg.angle != null ? cfg.angle : '—') + '°';
      cls += ' on';
    } else if (run) {
      text += ' ' + run.toUpperCase();
      cls += ' on';
    } else {
      text += ' IDLE';
    }
    parts.push('<span class="' + cls + '">' + text + '</span>');
  });
  statusStrip.innerHTML = parts.join('');
  toolbar.classList.toggle('armed', !!(state.any_latched || state.any_running));
}

function renderShoulder() {
  const cfg = shoulderCfg();
  const angle = cfg.angle != null ? Number(cfg.angle) : 90;
  const step = cfg.angle_step != null ? Number(cfg.angle_step) : 10;
  const display = document.getElementById('angleDisplay');
  const slider = document.getElementById('angleSlider');
  const hud = document.getElementById('shoulderHudAngle');
  if (display) display.textContent = angle + '°';
  if (hud) hud.textContent = 'SH ' + angle + '°';
  if (slider && document.activeElement !== slider) {
    slider.min = String(cfg.angle_min != null ? cfg.angle_min : 0);
    slider.max = String(cfg.angle_max != null ? cfg.angle_max : 180);
    slider.step = String(step);
    slider.value = String(angle);
  }
  const minIn = document.getElementById('posMinUs');
  const maxIn = document.getElementById('posMaxUs');
  if (minIn && document.activeElement !== minIn) minIn.value = cfg.min_us != null ? cfg.min_us : 1000;
  if (maxIn && document.activeElement !== maxIn) maxIn.value = cfg.max_us != null ? cfg.max_us : 2000;
  ['angleUp', 'angleDown'].forEach((id) => {
    const btn = document.getElementById(id);
    if (!btn) return;
    const sign = id === 'angleUp' ? 1 : -1;
    btn.dataset.delta = String(sign * step);
    btn.textContent = (sign > 0 ? '+' : '−') + step + '°';
  });
  const dpadUp = document.getElementById('dpadUp');
  const dpadDown = document.getElementById('dpadDown');
  if (dpadUp) dpadUp.dataset.delta = String(step);
  if (dpadDown) dpadDown.dataset.delta = String(-step);
}

function renderBase() {
  const run = state && state.running && state.running[String(BASE_CH)];
  const text = run === 'back' ? '◀ SPIN' : run === 'forth' ? 'SPIN ▶' : 'IDLE';
  const baseReadout = document.getElementById('baseReadout');
  const baseHud = document.getElementById('baseHudStatus');
  if (baseReadout) baseReadout.textContent = text;
  if (baseHud) baseHud.textContent = 'BASE ' + text;
  document.querySelectorAll('[data-ch="' + BASE_CH + '"]').forEach((btn) => {
    btn.classList.toggle('on', !!(run && btn.dataset.dir === run));
  });
}

function renderTools() {
  if (!state || !state.config) return;
  const presets = state.config.presets || {};
  const sequences = state.config.sequences || {};
  const presetList = document.getElementById('presetList');
  const sequenceList = document.getElementById('sequenceList');
  if (!presetList || !sequenceList) return;
  presetList.replaceChildren();
  sequenceList.replaceChildren();
  Object.keys(presets).forEach((name) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = presets[name].label || name;
    btn.onclick = () => post('/api/presets/' + encodeURIComponent(name) + '/apply', {});
    presetList.appendChild(btn);
  });
  Object.keys(sequences).forEach((name) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = sequences[name].label || name;
    btn.onclick = () => post('/api/sequences/' + encodeURIComponent(name) + '/run', {});
    sequenceList.appendChild(btn);
  });
  const maxOffset = document.getElementById('maxOffset');
  if (maxOffset && document.activeElement !== maxOffset) {
    maxOffset.value = state.config.max_offset_us || 400;
  }
  const cut = document.getElementById('cut');
  if (cut) cut.checked = !!state.config.cut_signal;
  const enc = document.getElementById('encoderNote');
  if (enc && state.config.encoders) enc.textContent = state.config.encoders.note || '';
}

function applyState(data) {
  state = Object.assign({}, state || {}, data);
  if (data.config) state.config = data.config;
  renderHardware(state.hardware);
  renderCamera(state.camera);
  renderStatusStrip();
  renderBase();
  renderShoulder();
  renderTools();
  if (state.config && state.config.ui && typeof state.config.ui.targeting === 'boolean') {
    // Prefer server only on first unlock if local unset — keep local toggle authoritative while session runs.
  }
}

function stopBaseHold() {
  clearInterval(baseHoldTimer);
  baseHoldTimer = null;
  if (baseHoldDir) {
    baseHoldDir = null;
    post('/api/stop', { ch: BASE_CH });
  }
  document.querySelectorAll('[data-ch="' + BASE_CH + '"]').forEach((b) => b.classList.remove('on'));
}

function startBaseHold(dir) {
  if (latchMode) {
    const cur = state && state.running && state.running[String(BASE_CH)];
    if (cur === dir) {
      post('/api/stop', { ch: BASE_CH });
      return;
    }
    post('/api/run', { ch: BASE_CH, dir, latch: true });
    return;
  }
  stopBaseHold();
  baseHoldDir = dir;
  post('/api/run', { ch: BASE_CH, dir, latch: false });
  baseHoldTimer = setInterval(() => {
    post('/api/run', { ch: BASE_CH, dir, latch: false });
  }, HOLD_INTERVAL);
}

function nudgeShoulder(delta) {
  return post('/api/position', { ch: SHOULDER_CH, delta: Number(delta) });
}

function setShoulderAngle(angle) {
  return post('/api/position', { ch: SHOULDER_CH, angle: Number(angle) });
}

function bindHoldButton(btn, dir) {
  const start = (e) => {
    e.preventDefault();
    try { btn.setPointerCapture(e.pointerId); } catch (_e) { /* ignore */ }
    startBaseHold(dir);
  };
  const end = () => { if (!latchMode) stopBaseHold(); };
  btn.addEventListener('pointerdown', start);
  btn.addEventListener('pointerup', end);
  btn.addEventListener('pointercancel', end);
  btn.addEventListener('lostpointercapture', end);
  btn.addEventListener('contextmenu', (e) => e.preventDefault());
}

async function unlock(nextToken) {
  token = (nextToken || '').trim();
  if (!token) {
    showGate('Token required.');
    return;
  }
  try {
    const info = await api('/api/config');
    sessionStorage.setItem(TOKEN_KEY, token);
    document.getElementById('latch').checked = latchMode;
    updateModeHint();
    applyState(info);
    setTargeting(targetingOn, false);
    showApp();
  } catch (err) {
    if (err.message !== 'unauthorized') showGate('Could not reach the server.');
  }
}

document.getElementById('unlock').addEventListener('click', () => {
  unlock(document.getElementById('token').value);
});
document.getElementById('token').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') unlock(document.getElementById('token').value);
});

document.getElementById('stopall').addEventListener('click', () => {
  stopBaseHold();
  post('/api/stop', { all: true, estop: true });
});
document.getElementById('cut').addEventListener('change', (e) => post('/api/config', { cut_signal: e.target.checked }));
document.getElementById('latch').addEventListener('change', (e) => {
  latchMode = e.target.checked;
  sessionStorage.setItem(LATCH_KEY, latchMode ? '1' : '0');
  updateModeHint();
  if (!latchMode) stopBaseHold();
});
document.getElementById('targetingToggle').addEventListener('change', (e) => {
  setTargeting(e.target.checked, true);
});
document.getElementById('theme').addEventListener('change', (e) => applyTheme(e.target.value));

bindHoldButton(document.getElementById('dpadLeft'), 'back');
bindHoldButton(document.getElementById('dpadRight'), 'forth');
document.getElementById('dpadStop').addEventListener('click', () => stopBaseHold());
document.getElementById('dpadUp').addEventListener('click', () => nudgeShoulder(10));
document.getElementById('dpadDown').addEventListener('click', () => nudgeShoulder(-10));
document.getElementById('angleUp').addEventListener('click', (e) => nudgeShoulder(e.currentTarget.dataset.delta || 10));
document.getElementById('angleDown').addEventListener('click', (e) => nudgeShoulder(e.currentTarget.dataset.delta || -10));
document.getElementById('angleSlider').addEventListener('change', (e) => setShoulderAngle(e.target.value));
document.getElementById('angleSlider').addEventListener('input', (e) => {
  document.getElementById('angleDisplay').textContent = e.target.value + '°';
});

document.getElementById('posCalSave').addEventListener('click', () => {
  const min_us = parseInt(document.getElementById('posMinUs').value, 10);
  const max_us = parseInt(document.getElementById('posMaxUs').value, 10);
  post('/api/config', { ch: SHOULDER_CH, min_us, max_us });
});

document.getElementById('presetSave').addEventListener('click', async () => {
  const name = (document.getElementById('presetName').value || 'custom').trim().slice(0, 40);
  await post('/api/presets/' + encodeURIComponent(name) + '/save', { label: name });
});
document.getElementById('sequenceStop').addEventListener('click', () => post('/api/sequences/stop', {}));
document.getElementById('maxOffset').addEventListener('change', (e) => {
  post('/api/config', { max_offset_us: parseInt(e.target.value, 10) });
});
document.getElementById('selfTest').addEventListener('click', async () => {
  if (!confirm('Run a short motion test on active joints?')) return;
  setStatus('Self-test…');
  try {
    const data = await api('/api/selftest', { method: 'POST', body: {} });
    setStatus(data.ok ? 'Self-test finished.' : (data.error || 'Self-test failed'));
  } catch (err) {
    setStatus(err.message || 'Self-test failed');
  }
});

document.getElementById('cameraStart').addEventListener('click', async () => {
  setStatus('Starting optic…');
  try {
    await api('/api/camera/start', { method: 'POST', body: {} });
    const feed = document.getElementById('cameraFeed');
    const placeholder = document.getElementById('cameraPlaceholder');
    if (feed) {
      feed.hidden = false;
      feed.src = cameraStreamUrl();
    }
    if (placeholder) placeholder.hidden = true;
    setStatus('Optic live.');
  } catch (err) {
    setStatus(err.message || 'Camera start failed');
  }
});
document.getElementById('cameraStop').addEventListener('click', async () => {
  try {
    await api('/api/camera/stop', { method: 'POST', body: {} });
    const feed = document.getElementById('cameraFeed');
    if (feed) { feed.removeAttribute('src'); feed.hidden = true; }
    const placeholder = document.getElementById('cameraPlaceholder');
    if (placeholder) { placeholder.hidden = false; placeholder.textContent = 'NO SIGNAL'; }
    setStatus('Optic stopped.');
  } catch (err) {
    setStatus(err.message || 'Camera stop failed');
  }
});
document.getElementById('cameraSnap').addEventListener('click', async () => {
  setStatus('Capturing…');
  try {
    const r = await fetch('/api/camera/snapshot?token=' + encodeURIComponent(token), {
      headers: { 'X-Servo-Token': token },
    });
    if (r.status === 401) {
      sessionStorage.removeItem(TOKEN_KEY);
      token = '';
      showGate('Wrong or missing token.');
      return;
    }
    if (!r.ok) {
      const data = await r.json().catch(() => ({}));
      throw new Error(data.error || 'Snapshot failed');
    }
    const blob = await r.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    a.href = url;
    a.download = 'arm-snap-' + stamp + '.jpg';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    setStatus('Snapshot saved.');
  } catch (err) {
    setStatus(err.message || 'Snapshot failed');
  }
});

// Need config POST to accept min_us/max_us for positional channel
// (handled in web.py — add if missing)

window.addEventListener('keydown', (e) => {
  if (!appEl.classList.contains('open')) return;
  if (e.target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
  if (keysDown.has(e.code)) {
    if (e.code === 'ArrowLeft' || e.code === 'ArrowRight') e.preventDefault();
    return;
  }
  keysDown.add(e.code);
  if (e.code === 'ArrowLeft') {
    e.preventDefault();
    startBaseHold('back');
  } else if (e.code === 'ArrowRight') {
    e.preventDefault();
    startBaseHold('forth');
  } else if (e.code === 'ArrowUp') {
    e.preventDefault();
    nudgeShoulder(10);
  } else if (e.code === 'ArrowDown') {
    e.preventDefault();
    nudgeShoulder(-10);
  } else if (e.code === 'Space') {
    e.preventDefault();
    stopBaseHold();
  } else if (e.code === 'Escape') {
    e.preventDefault();
    stopBaseHold();
    post('/api/stop', { all: true, estop: true });
  }
});

window.addEventListener('keyup', (e) => {
  keysDown.delete(e.code);
  if (!appEl.classList.contains('open')) return;
  if (e.code === 'ArrowLeft' || e.code === 'ArrowRight') {
    if (!latchMode) stopBaseHold();
  }
});

window.addEventListener('blur', () => {
  keysDown.clear();
  if (!latchMode) stopBaseHold();
});

applyTheme(localStorage.getItem(THEME_KEY) || 'anduril');
setTargeting(targetingOn, false);
document.documentElement.style.background = '#070b10';
document.body.style.backgroundColor = '#070b10';

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

if (token) unlock(token);
else showGate('');
