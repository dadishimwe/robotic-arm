const HOLD_INTERVAL = 200;
const STATUS_INTERVAL = 1000;
const TOKEN_KEY = 'servo_token';
const LATCH_KEY = 'servo_latch';
const THEME_KEY = 'servo_theme';
const TARGET_KEY = 'arm_targeting';
const BASE_CH = 0;
const SHOULDER_CH = 1;
const ELBOW_CH = 2;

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
let role = 'operator';
let statusTimer = null;
let baseHoldTimer = null;
let baseHoldDir = null;
let camErrorStreak = 0;
let lastAutoEstop = null;
let lastIdleDisarm = null;
const keysDown = new Set();
const gamepadPrev = {};

function setStatus(msg) { statusEl.textContent = msg || ''; }

function isOperator() { return role === 'operator'; }

const THEMES = {
  anduril: { label: 'Lattice / Anduril', color: '#070b10' },
  phosphor: { label: 'Phosphor CRT', color: '#020803' },
  nocturne: { label: 'Nocturne Amber', color: '#0c0906' },
  arctic: { label: 'Arctic Daylight', color: '#d8e4ec' },
  ember: { label: 'Ember Foundry', color: '#0a0606' },
  radar: { label: 'Radar Field', color: '#0c1008' },
  slate: { label: 'Slate Bridge', color: '#0a0e14' },
};

function applyTheme(theme) {
  let value = theme || 'anduril';
  if (value === 'system' || value === 'light' || value === 'dark' || !THEMES[value]) {
    value = 'anduril';
  }
  document.documentElement.dataset.theme = value;
  localStorage.setItem(THEME_KEY, value);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', THEMES[value].color);
  document.documentElement.style.background = THEMES[value].color;
  document.body.style.backgroundColor = THEMES[value].color;
  const sel = document.getElementById('theme');
  if (sel) sel.value = value;
}

function updateModeHint() {
  if (!isOperator()) {
    modeHint.textContent = 'VIEWER · read-only optic';
    return;
  }
  const armed = !!(state && state.armed);
  const tracking = !!(state && state.track && state.track.enabled);
  modeHint.textContent = armed
    ? (tracking
      ? 'ARMED · TRACK motion center-lock · E-STOP or TRACK off to kill'
      : (latchMode
        ? 'ARMED · LOCK base · click optic to aim · U/D joints'
        : 'ARMED · hold ← → base · click optic to aim'))
    : 'DISARMED · enable ARMED to drive (LOCK ≠ arm)';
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
  if (data.role) role = data.role;
  if (data.hardware || data.running || data.camera || data.config || typeof data.armed === 'boolean') {
    applyState(data);
  }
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
  document.body.classList.remove('is-viewer');
  if (msg) setStatus(msg);
}

function showApp() {
  gateEl.classList.remove('open');
  appEl.classList.add('open');
  document.body.classList.toggle('is-viewer', !isOperator());
  setStatus('');
  startPolling();
  refreshGallery();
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
  return [BASE_CH, SHOULDER_CH, ELBOW_CH];
}

function chCfg(ch) {
  return (state && state.config && state.config.channels && state.config.channels[String(ch)]) || {};
}

function cameraStreamUrl() {
  return '/api/camera/stream?token=' + encodeURIComponent(token) + '&t=' + Date.now();
}

function renderHardware(hw) {
  if (!hw) return;
  if (hw.connected) {
    // Landscape CSS hides .ok; portrait still shows briefly if needed.
    hwBanner.className = 'banner ok';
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
  const opticLabel = document.getElementById('opticLabel');
  const resSel = document.getElementById('camRes');
  if (!cam) return;

  if (opticLabel) {
    const be = (cam.backend || '').toUpperCase() || 'OPTIC';
    const sensor = cam.sensor ? String(cam.sensor).toUpperCase() : '';
    opticLabel.textContent = 'OPTIC // ' + be + (sensor ? ' // ' + sensor : '');
  }
  if (resSel) {
    const q = (cam.quality || (state && state.config && state.config.ui && state.config.ui.cam_quality) || 'lq');
    if (document.activeElement !== resSel) resSel.value = q;
    resSel.disabled = !isOperator();
  }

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
      ? ('LIVE ' + ((cam.size && cam.size.join('×')) || ''))
      : 'STANDBY';
  }
  if (snapBtn) snapBtn.disabled = !isOperator();
  if (startBtn) startBtn.disabled = !isOperator() || !!cam.streaming;
  if (stopBtn) stopBtn.disabled = !isOperator() || !cam.streaming;
  if (cam.streaming) {
    if (feed && (!feed.src || feed.hidden)) {
      feed.hidden = false;
      if (placeholder) placeholder.hidden = true;
      feed.src = cameraStreamUrl();
    }
  } else {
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
  if (persist && isOperator()) post('/api/ui', { targeting: targetingOn });
}

function renderStatusStrip() {
  if (!state) return;
  const labels = (state.config && state.config.labels) || {};
  const parts = [];
  parts.push('<span class="pill ' + (state.armed ? 'danger' : '') + '">'
    + (state.armed ? 'ARMED' : 'SAFE') + '</span>');
  if (state.armed && state.idle_disarm_in_s != null) {
    const m = Math.floor(state.idle_disarm_in_s / 60);
    const s = state.idle_disarm_in_s % 60;
    parts.push('<span class="pill warn">IDLE ' + m + ':' + String(s).padStart(2, '0') + '</span>');
  }
  parts.push('<span class="pill ' + (state.hardware && state.hardware.connected ? 'on' : 'warn') + '">'
    + (state.hardware && state.hardware.connected ? 'BOARD OK' : 'DEMO') + '</span>');
  if (role === 'viewer') parts.push('<span class="pill warn">VIEWER</span>');
  if (state.camera) {
    let camCls = 'pill';
    let camText = 'CAM OFF';
    if (!state.camera.available) { camCls += ' warn'; camText = 'CAM N/A'; }
    else if (state.camera.streaming) { camCls += ' on'; camText = 'CAM LIVE'; }
    parts.push('<span class="' + camCls + '">' + camText + '</span>');
  }
  if (state.track) {
    let trCls = 'pill';
    let trText = 'TRACK OFF';
    if (!state.track.opencv) { trCls += ' warn'; trText = 'TRACK N/A'; }
    else if (state.track.enabled && state.track.active) { trCls += ' on'; trText = 'TRACK'; }
    else if (state.track.enabled) { trCls += ' warn'; trText = 'TRACK IDLE'; }
    parts.push('<span class="' + trCls + '">' + trText + '</span>');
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
  toolbar.classList.toggle('is-armed', !!state.armed);
  toolbar.classList.toggle('is-viewer', !isOperator());

  if (state.auto_estop_reason && state.auto_estop_reason !== lastAutoEstop) {
    lastAutoEstop = state.auto_estop_reason;
    setStatus('Auto E-STOP: ' + state.auto_estop_reason);
  }
  if (state.idle_disarm_reason && state.idle_disarm_reason !== lastIdleDisarm) {
    lastIdleDisarm = state.idle_disarm_reason;
    setStatus('Idle auto-disarm: ' + state.idle_disarm_reason + ' — re-enable ARMED to drive');
    const armedEl = document.getElementById('armedToggle');
    if (armedEl) armedEl.checked = false;
  }
}

function renderJoint(ch, displayId, sliderId, hudId, prefix) {
  const cfg = chCfg(ch);
  const angle = cfg.angle != null ? Number(cfg.angle) : 90;
  const step = cfg.angle_step != null ? Number(cfg.angle_step) : 10;
  const softMin = cfg.soft_min != null ? Number(cfg.soft_min) : 0;
  const softMax = cfg.soft_max != null ? Number(cfg.soft_max) : 180;
  const display = document.getElementById(displayId);
  const slider = document.getElementById(sliderId);
  const hud = document.getElementById(hudId);
  if (display) display.textContent = angle + '°';
  if (hud) hud.textContent = prefix + ' ' + angle + '°';
  if (slider && document.activeElement !== slider) {
    slider.min = String(softMin);
    slider.max = String(softMax);
    slider.step = String(step);
    slider.value = String(angle);
    slider.disabled = !isOperator();
  }
}

function renderShoulder() {
  renderJoint(SHOULDER_CH, 'angleDisplay', 'angleSlider', 'shoulderHudAngle', 'SH');
  const cfg = chCfg(SHOULDER_CH);
  const step = cfg.angle_step != null ? Number(cfg.angle_step) : 10;
  const minIn = document.getElementById('posMinUs');
  const maxIn = document.getElementById('posMaxUs');
  const softMin = document.getElementById('softMin');
  const softMax = document.getElementById('softMax');
  if (minIn && document.activeElement !== minIn) minIn.value = cfg.min_us != null ? cfg.min_us : 600;
  if (maxIn && document.activeElement !== maxIn) maxIn.value = cfg.max_us != null ? cfg.max_us : 2400;
  if (softMin && document.activeElement !== softMin) softMin.value = cfg.soft_min != null ? cfg.soft_min : 10;
  if (softMax && document.activeElement !== softMax) softMax.value = cfg.soft_max != null ? cfg.soft_max : 170;
  ['angleUp', 'angleDown'].forEach((id) => {
    const btn = document.getElementById(id);
    if (!btn) return;
    const sign = id === 'angleUp' ? 1 : -1;
    btn.dataset.delta = String(sign * step);
    btn.textContent = (sign > 0 ? '+' : '−') + step + '°';
    btn.disabled = !isOperator();
  });
  const dpadUp = document.getElementById('dpadUp');
  const dpadDown = document.getElementById('dpadDown');
  if (dpadUp) dpadUp.dataset.delta = String(step);
  if (dpadDown) dpadDown.dataset.delta = String(-step);
}

function renderElbow() {
  renderJoint(ELBOW_CH, 'elbowDisplay', 'elbowSlider', 'elbowHudAngle', 'EL');
  const cfg = chCfg(ELBOW_CH);
  const step = cfg.angle_step != null ? Number(cfg.angle_step) : 10;
  ['elbowUp', 'elbowDown'].forEach((id) => {
    const btn = document.getElementById(id);
    if (!btn) return;
    const sign = id === 'elbowUp' ? 1 : -1;
    btn.dataset.delta = String(sign * step);
    btn.textContent = (sign > 0 ? '+' : '−') + step + '°';
    btn.disabled = !isOperator();
  });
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

function renderSlew() {
  const slew = (state && state.config && state.config.ui && state.config.ui.slew) || 'norm';
  document.querySelectorAll('.slew-btn').forEach((btn) => {
    btn.classList.toggle('on', btn.dataset.slew === slew);
    btn.disabled = !isOperator();
  });
}

function renderArmed() {
  const el = document.getElementById('armedToggle');
  if (el) {
    el.checked = !!(state && state.armed);
    el.disabled = !isOperator();
  }
  updateModeHint();
}

function renderTrack() {
  const el = document.getElementById('trackToggle');
  if (!el) return;
  const tr = state && state.track;
  const uiOn = !!(state && state.config && state.config.ui && state.config.ui.track_motion);
  const enabled = !!(tr && tr.enabled) || uiOn;
  if (document.activeElement !== el) el.checked = enabled;
  el.disabled = !isOperator() || !!(tr && tr.opencv === false);
  if (tr && tr.opencv === false) {
    el.title = tr.error || 'OpenCV required for TRACK';
  } else {
    el.title = 'Motion center-lock (kill switch). Requires CAM ON + ARMED + OpenCV.';
  }
}

function renderEvents() {
  const list = document.getElementById('eventList');
  if (!list) return;
  const events = (state && state.events) || [];
  list.replaceChildren();
  if (!isOperator()) {
    const li = document.createElement('li');
    li.textContent = 'Operator only';
    list.appendChild(li);
    return;
  }
  events.slice().reverse().forEach((ev) => {
    const li = document.createElement('li');
    const bits = [ev.ts || '', ev.kind || ''];
    Object.keys(ev).forEach((k) => {
      if (k === 'ts' || k === 'kind') return;
      bits.push(k + '=' + ev[k]);
    });
    li.textContent = bits.join(' ');
    list.appendChild(li);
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
    btn.disabled = !isOperator();
    btn.onclick = () => applyPreset(name);
    presetList.appendChild(btn);
  });
  Object.keys(sequences).forEach((name) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = sequences[name].label || name;
    btn.disabled = !isOperator();
    btn.onclick = () => post('/api/sequences/' + encodeURIComponent(name) + '/run', {});
    sequenceList.appendChild(btn);
  });
  const maxOffset = document.getElementById('maxOffset');
  if (maxOffset && document.activeElement !== maxOffset) {
    maxOffset.value = state.config.max_offset_us || 400;
    maxOffset.disabled = !isOperator();
  }
  const idleIn = document.getElementById('idleDisarmMin');
  if (idleIn && document.activeElement !== idleIn) {
    const v = (state.config.ui && state.config.ui.idle_disarm_min != null)
      ? state.config.ui.idle_disarm_min
      : (state.idle_disarm_min != null ? state.idle_disarm_min : 10);
    idleIn.value = v;
    idleIn.disabled = !isOperator();
  }
  const cut = document.getElementById('cut');
  if (cut) {
    cut.checked = !!state.config.cut_signal;
    cut.disabled = !isOperator();
  }
  const enc = document.getElementById('encoderNote');
  if (enc && state.config.encoders) enc.textContent = state.config.encoders.note || '';
  renderSlew();
  renderEvents();
}

function applyState(data) {
  state = Object.assign({}, state || {}, data);
  if (data.config) state.config = data.config;
  if (data.role) role = data.role;
  if (typeof data.armed === 'boolean') state.armed = data.armed;
  renderHardware(state.hardware);
  renderCamera(state.camera);
  renderTrack();
  renderStatusStrip();
  renderBase();
  renderShoulder();
  renderElbow();
  renderArmed();
  renderTools();
  watchCameraHealth();
}

function watchCameraHealth() {
  const feed = document.getElementById('cameraFeed');
  if (!feed || !state || !state.camera || !state.camera.streaming) {
    camErrorStreak = 0;
    return;
  }
  // Rely on img error handler (bound once below).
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

function ensureArmedOrToast() {
  if (state && state.armed) return true;
  setStatus('Arm the system (ARMED) before driving.');
  return false;
}

function startBaseHold(dir) {
  if (!isOperator()) return;
  if (!ensureArmedOrToast()) return;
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

function nudgeJoint(ch, delta) {
  if (!isOperator()) return;
  if (!ensureArmedOrToast()) return;
  return post('/api/position', { ch, delta: Number(delta) });
}

function setJointAngle(ch, angle) {
  if (!isOperator()) return;
  if (!ensureArmedOrToast()) return;
  return post('/api/position', { ch, angle: Number(angle) });
}

function applyPreset(name) {
  if (!isOperator()) return;
  if (!ensureArmedOrToast()) return;
  return post('/api/presets/' + encodeURIComponent(name) + '/apply', {});
}

function bindHoldButton(btn, dir) {
  if (!btn) return;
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

function containMetrics(el) {
  const rect = el.getBoundingClientRect();
  const feed = document.getElementById('cameraFeed');
  let contentW = rect.width;
  let contentH = rect.height;
  let offsetX = 0;
  let offsetY = 0;
  if (feed && feed.naturalWidth && feed.naturalHeight) {
    const scale = Math.min(rect.width / feed.naturalWidth, rect.height / feed.naturalHeight);
    contentW = feed.naturalWidth * scale;
    contentH = feed.naturalHeight * scale;
    offsetX = (rect.width - contentW) / 2;
    offsetY = (rect.height - contentH) / 2;
  }
  return { rect, contentW, contentH, offsetX, offsetY };
}

function handleOpticClick(e) {
  if (!isOperator() || !targetingOn) return;
  if (!ensureArmedOrToast()) return;
  const viewport = document.getElementById('opticViewport');
  const { rect, contentW, contentH, offsetX, offsetY } = containMetrics(viewport);
  const x = e.clientX - rect.left - offsetX;
  const y = e.clientY - rect.top - offsetY;
  if (x < 0 || y < 0 || x > contentW || y > contentH) return;
  const dx = (x / contentW) * 2 - 1;
  const dy = (y / contentH) * 2 - 1;
  setStatus('AIM dx=' + dx.toFixed(2) + ' dy=' + dy.toFixed(2));
  post('/api/aim', { dx, dy });
}

async function refreshGallery() {
  const strip = document.getElementById('galleryStrip');
  if (!strip || !token) return;
  try {
    const data = await api('/api/camera/gallery');
    strip.replaceChildren();
    (data.items || []).forEach((item) => {
      const fig = document.createElement('figure');
      const a = document.createElement('a');
      a.href = '/api/camera/gallery/' + encodeURIComponent(item.name) + '?token=' + encodeURIComponent(token);
      a.target = '_blank';
      a.rel = 'noopener';
      const img = document.createElement('img');
      img.src = a.href;
      img.alt = item.name;
      a.appendChild(img);
      fig.appendChild(a);
      if (isOperator()) {
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'snap-del';
        del.textContent = '×';
        del.onclick = async (ev) => {
          ev.preventDefault();
          await api('/api/camera/gallery/' + encodeURIComponent(item.name), { method: 'DELETE', body: {} });
          refreshGallery();
        };
        fig.appendChild(del);
      }
      strip.appendChild(fig);
    });
  } catch (_e) { /* ignore */ }
}

async function unlock(nextToken) {
  token = (nextToken || '').trim();
  if (!token) {
    showGate('Token required.');
    return;
  }
  try {
    const info = await api('/api/hello', { method: 'POST', body: {} });
    sessionStorage.setItem(TOKEN_KEY, token);
    document.getElementById('latch').checked = latchMode;
    role = info.role || role;
    applyState(info);
    setTargeting(targetingOn, false);
    showApp();
  } catch (err) {
    if (err.message !== 'unauthorized') showGate('Could not reach the server.');
  }
}

function openSettings() {
  document.body.classList.add('settings-open');
  const drawer = document.getElementById('settingsDrawer');
  if (drawer) drawer.setAttribute('aria-hidden', 'false');
}

function closeSettings() {
  document.body.classList.remove('settings-open');
  const drawer = document.getElementById('settingsDrawer');
  if (drawer) drawer.setAttribute('aria-hidden', 'true');
}

function toggleSettings() {
  if (document.body.classList.contains('settings-open')) closeSettings();
  else openSettings();
}

document.getElementById('unlock').addEventListener('click', () => {
  unlock(document.getElementById('token').value);
});
document.getElementById('token').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') unlock(document.getElementById('token').value);
});

const settingsOpenBtn = document.getElementById('settingsOpen');
const settingsCloseBtn = document.getElementById('settingsClose');
const settingsBackdrop = document.getElementById('settingsBackdrop');
if (settingsOpenBtn) settingsOpenBtn.addEventListener('click', openSettings);
if (settingsCloseBtn) settingsCloseBtn.addEventListener('click', closeSettings);
if (settingsBackdrop) settingsBackdrop.addEventListener('click', closeSettings);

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
document.getElementById('armedToggle').addEventListener('change', (e) => {
  post('/api/arm', { armed: e.target.checked });
});
document.getElementById('targetingToggle').addEventListener('change', (e) => {
  setTargeting(e.target.checked, true);
});
const trackToggle = document.getElementById('trackToggle');
if (trackToggle) {
  trackToggle.addEventListener('change', async (e) => {
    const want = !!e.target.checked;
    if (want && state && !state.armed) {
      setStatus('Arm the system (ARMED) before TRACK.');
    }
    if (want && state && state.camera && !state.camera.streaming) {
      setStatus('CAM ON required for TRACK.');
    }
    try {
      await api('/api/ui', { method: 'POST', body: { track_motion: want } });
      setStatus(want ? 'TRACK on — motion center-lock.' : 'TRACK off.');
    } catch (err) {
      e.target.checked = false;
      setStatus(err.message || 'TRACK failed');
    }
  });
}
document.getElementById('theme').addEventListener('change', (e) => applyTheme(e.target.value));

document.getElementById('homeBtn').addEventListener('click', () => applyPreset('home'));
document.getElementById('parkBtn').addEventListener('click', () => applyPreset('fold'));
document.querySelectorAll('.slew-btn').forEach((btn) => {
  btn.addEventListener('click', () => post('/api/ui', { slew: btn.dataset.slew }));
});
async function applyCamResolution(next) {
  const feed = document.getElementById('cameraFeed');
  const placeholder = document.getElementById('cameraPlaceholder');
  const wasLive = !!(state && state.camera && state.camera.streaming);
  if (feed) {
    feed.removeAttribute('src');
    feed.hidden = true;
  }
  if (placeholder && wasLive) {
    placeholder.hidden = false;
    placeholder.textContent = 'SWITCHING RES…';
  }
  setStatus('Setting optic to ' + String(next).toUpperCase() + '…');
  try {
    const data = await api('/api/ui', { method: 'POST', body: { cam_quality: next } });
    if (data.warning) setStatus(data.warning);
    else setStatus('Optic ' + ((data.camera && data.camera.quality) || next).toUpperCase());
    if (wasLive || (data.camera && data.camera.streaming)) {
      if (feed) {
        feed.hidden = false;
        feed.src = cameraStreamUrl();
      }
      if (placeholder) placeholder.hidden = true;
    } else if (placeholder) {
      placeholder.hidden = false;
      placeholder.textContent = 'NO SIGNAL';
    }
  } catch (err) {
    setStatus(err.message || 'Resolution change failed');
    if (placeholder) {
      placeholder.hidden = false;
      placeholder.textContent = 'NO SIGNAL';
    }
    if (state && state.camera) renderCamera(state.camera);
  }
}

document.getElementById('camRes').addEventListener('change', (e) => {
  applyCamResolution(e.target.value);
});

bindHoldButton(document.getElementById('dpadLeft'), 'back');
bindHoldButton(document.getElementById('dpadRight'), 'forth');
document.getElementById('dpadStop').addEventListener('click', () => stopBaseHold());
document.getElementById('dpadUp').addEventListener('click', () => nudgeJoint(SHOULDER_CH, 10));
document.getElementById('dpadDown').addEventListener('click', () => nudgeJoint(SHOULDER_CH, -10));
document.getElementById('angleUp').addEventListener('click', (e) => nudgeJoint(SHOULDER_CH, e.currentTarget.dataset.delta || 10));
document.getElementById('angleDown').addEventListener('click', (e) => nudgeJoint(SHOULDER_CH, e.currentTarget.dataset.delta || -10));
document.getElementById('angleSlider').addEventListener('change', (e) => setJointAngle(SHOULDER_CH, e.target.value));
document.getElementById('angleSlider').addEventListener('input', (e) => {
  document.getElementById('angleDisplay').textContent = e.target.value + '°';
});
document.getElementById('elbowUp').addEventListener('click', (e) => nudgeJoint(ELBOW_CH, e.currentTarget.dataset.delta || 10));
document.getElementById('elbowDown').addEventListener('click', (e) => nudgeJoint(ELBOW_CH, e.currentTarget.dataset.delta || -10));
document.getElementById('elbowSlider').addEventListener('change', (e) => setJointAngle(ELBOW_CH, e.target.value));
document.getElementById('elbowSlider').addEventListener('input', (e) => {
  document.getElementById('elbowDisplay').textContent = e.target.value + '°';
});

document.getElementById('posCalSave').addEventListener('click', () => {
  post('/api/config', {
    ch: SHOULDER_CH,
    min_us: parseInt(document.getElementById('posMinUs').value, 10),
    max_us: parseInt(document.getElementById('posMaxUs').value, 10),
    soft_min: parseInt(document.getElementById('softMin').value, 10),
    soft_max: parseInt(document.getElementById('softMax').value, 10),
  });
});

document.getElementById('presetSave').addEventListener('click', async () => {
  const name = (document.getElementById('presetName').value || 'custom').trim().slice(0, 40);
  await post('/api/presets/' + encodeURIComponent(name) + '/save', { label: name });
});
document.getElementById('sequenceStop').addEventListener('click', () => post('/api/sequences/stop', {}));
document.getElementById('maxOffset').addEventListener('change', (e) => {
  post('/api/config', { max_offset_us: parseInt(e.target.value, 10) });
});
document.getElementById('idleDisarmMin').addEventListener('change', (e) => {
  post('/api/ui', { idle_disarm_min: parseInt(e.target.value, 10) });
});
document.getElementById('selfTest').addEventListener('click', async () => {
  if (!ensureArmedOrToast()) return;
  if (!confirm('Run a short motion test on active joints?')) return;
  setStatus('Self-test…');
  try {
    const data = await api('/api/selftest', { method: 'POST', body: {} });
    setStatus(data.ok ? 'Self-test finished.' : (data.error || 'Self-test failed'));
  } catch (err) {
    setStatus(err.message || 'Self-test failed');
  }
});

document.getElementById('opticViewport').addEventListener('click', handleOpticClick);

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
    setStatus('Snapshot saved to gallery.');
    refreshGallery();
  } catch (err) {
    setStatus(err.message || 'Snapshot failed');
  }
});

const feedEl = document.getElementById('cameraFeed');
if (feedEl) {
  feedEl.addEventListener('error', () => {
    camErrorStreak += 1;
    if (camErrorStreak >= 2 && state && state.armed) {
      setStatus('Camera stream lost — E-STOP');
      stopBaseHold();
      post('/api/stop', { all: true, estop: true });
      camErrorStreak = 0;
    }
  });
  feedEl.addEventListener('load', () => { camErrorStreak = 0; });
}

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
    nudgeJoint(SHOULDER_CH, 10);
  } else if (e.code === 'ArrowDown') {
    e.preventDefault();
    nudgeJoint(SHOULDER_CH, -10);
  } else if (e.code === 'KeyQ') {
    e.preventDefault();
    nudgeJoint(ELBOW_CH, 10);
  } else if (e.code === 'KeyA') {
    e.preventDefault();
    nudgeJoint(ELBOW_CH, -10);
  } else if (e.code === 'Space') {
    e.preventDefault();
    stopBaseHold();
  } else if (e.code === 'Escape') {
    e.preventDefault();
    if (document.body.classList.contains('settings-open')) {
      closeSettings();
      return;
    }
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

function pollGamepad() {
  if (!appEl.classList.contains('open') || !isOperator()) {
    requestAnimationFrame(pollGamepad);
    return;
  }
  const pads = navigator.getGamepads ? navigator.getGamepads() : [];
  for (let i = 0; i < pads.length; i++) {
    const gp = pads[i];
    if (!gp) continue;
    const ax0 = gp.axes[0] || 0;
    const ax1 = gp.axes[1] || 0;
    const dead = 0.35;
    if (Math.abs(ax0) > dead) {
      if (ax0 < 0) startBaseHold('back');
      else startBaseHold('forth');
    } else if (baseHoldDir && !latchMode && !(keysDown.has('ArrowLeft') || keysDown.has('ArrowRight'))) {
      // release if stick centered and not keyboard-holding
      const prev = gamepadPrev[gp.index] || {};
      if (prev.ax0 && Math.abs(prev.ax0) > dead) stopBaseHold();
    }
    const buttons = gp.buttons || [];
    const up = buttons[12] && buttons[12].pressed;
    const down = buttons[13] && buttons[13].pressed;
    const prev = gamepadPrev[gp.index] || {};
    if (up && !prev.up) nudgeJoint(SHOULDER_CH, 10);
    if (down && !prev.down) nudgeJoint(SHOULDER_CH, -10);
    if (buttons[1] && buttons[1].pressed && !prev.b) {
      stopBaseHold();
      post('/api/stop', { all: true, estop: true });
    }
    gamepadPrev[gp.index] = { ax0, up, down, b: !!(buttons[1] && buttons[1].pressed) };
  }
  requestAnimationFrame(pollGamepad);
}
requestAnimationFrame(pollGamepad);

applyTheme(localStorage.getItem(THEME_KEY) || 'anduril');
setTargeting(targetingOn, false);

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

if (token) unlock(token);
else showGate('');
