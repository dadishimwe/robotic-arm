const HOLD_INTERVAL = 200;
const STATUS_INTERVAL = 1000;
const TOKEN_KEY = 'servo_token';
const LATCH_KEY = 'servo_latch';
const THEME_KEY = 'servo_theme';

const statusEl = document.getElementById('status');
const gateEl = document.getElementById('gate');
const appEl = document.getElementById('app');
const hwBanner = document.getElementById('hwBanner');
const modeHint = document.getElementById('modeHint');
const toolbar = document.getElementById('toolbar');
const statusStrip = document.getElementById('statusStrip');

let token = sessionStorage.getItem(TOKEN_KEY) || '';
let latchMode = sessionStorage.getItem(LATCH_KEY) === '1';
let state = null;
const active = {};
let statusTimer = null;
let building = false;

function setStatus(msg) { statusEl.textContent = msg || ''; }

function applyTheme(theme) {
  const value = theme || 'system';
  document.documentElement.dataset.theme = value;
  localStorage.setItem(THEME_KEY, value);
  const sel = document.getElementById('theme');
  if (sel) sel.value = value;
}

function updateModeHint() {
  modeHint.textContent = latchMode
    ? 'Lock on · tap a direction to run, tap again to stop'
    : 'Hold to move · release to stop';
}

function headers(extra) {
  const h = {
    'Content-Type': 'application/json',
    'X-Servo-Token': token,
  };
  return Object.assign(h, extra || {});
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
if (data.hardware || data.running || data.camera) applyState(data);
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

function setButtonState(ch, dir) {
  active[ch] = dir;
  document.querySelectorAll('[data-ch="' + ch + '"]').forEach((btn) => {
    btn.classList.toggle('on', dir && btn.dataset.dir === dir);
  });
  const tag = document.querySelector('[data-run-tag="' + ch + '"]');
  if (tag) {
    tag.textContent = dir ? (dir + (state && state.latched && state.latched[String(ch)] ? ' · latched' : '')) : 'idle';
    tag.classList.toggle('on', !!dir);
  }
}

function speedLabel(delta) {
  const d = Math.abs(delta);
  if (d === 0) return 'neutral / stop';
  if (d < 20) return 'very slow creep';
  if (d < 50) return 'slow';
  if (d < 100) return 'medium';
  if (d < 200) return 'fast';
  return 'very fast';
}

function renderHardware(hw) {
  if (!hw) return;
  if (hw.connected) {
    hwBanner.className = 'banner ok show';
    hwBanner.innerHTML = '<div><strong>PCA9685 connected</strong>I2C device at '
      + hw.address + '.</div><button type="button" id="retryHw">Recheck</button>';
  } else {
    const lost = hw.lost;
    hwBanner.className = 'banner ' + (lost ? 'danger' : 'warn') + ' show';
    const title = lost ? 'PCA9685 connection lost' : 'No PCA9685 detected';
    const err = hw.error || ('No I2C device at address: ' + hw.address);
    hwBanner.innerHTML = '<div><strong>' + title + '</strong>UI stays up in demo mode. '
      + 'Motors will not move until the board answers at ' + hw.address + '.'
      + '<br><span style="opacity:.85">' + err + '</span></div>'
      + '<button type="button" id="retryHw">Retry connect</button>';
  }
  const btn = document.getElementById('retryHw');
  if (btn) btn.onclick = () => post('/api/hardware/retry', {});
}


function renderStatusStrip() {
  if (!state) return;
  const labels = (state.config && state.config.labels) || {};
  const parts = [];
  parts.push('<span class="pill ' + (state.hardware.connected ? 'on' : 'warn') + '">'
    + (state.hardware.connected ? 'Board OK' : 'Demo mode') + '</span>');
  if (state.camera) {
    let camCls = 'pill';
    let camText = 'Cam off';
    if (!state.camera.available) { camCls += ' warn'; camText = 'Cam N/A'; }
    else if (state.camera.streaming) { camCls += ' on'; camText = 'Cam live'; }
    parts.push('<span class="' + camCls + '">' + camText + '</span>');
  }
  if (state.sequence && state.sequence.running) {
    parts.push('<span class="pill on">Sequence: ' + (state.sequence.label || state.sequence.name) + '</span>');
  }

  (state.channels || []).forEach((ch) => {
    const run = state.running[String(ch)];
    const hit = state.feedback && state.feedback.limits && state.feedback.limits.triggered[String(ch)];
    let cls = 'pill';
    let text = (labels[String(ch)] || ('CH' + ch)) + ': idle';
    if (hit) { cls += ' danger'; text = (labels[String(ch)] || ('CH' + ch)) + ': LIMIT'; }
    else if (run) { cls += ' on'; text = (labels[String(ch)] || ('CH' + ch)) + ': ' + run; }
    parts.push('<span class="' + cls + '">' + text + '</span>');
  });

  if (state.feedback && state.feedback.encoders) {
    const enc = state.feedback.encoders;
    parts.push('<span class="pill">' + (enc.enabled ? 'Encoders on' : 'Encoders later') + '</span>');
  }
  statusStrip.innerHTML = parts.join('');
  toolbar.classList.toggle('armed', !!(state.any_latched || state.any_running || (state.sequence && state.sequence.running)));
}

function renderTools() {
  if (!state || !state.config) return;
  const presets = state.config.presets || {};
  const sequences = state.config.sequences || {};
  const presetList = document.getElementById('presetList');
  const sequenceList = document.getElementById('sequenceList');
  presetList.replaceChildren();
  sequenceList.replaceChildren();

  Object.keys(presets).forEach((name) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'chip';
    btn.textContent = presets[name].label || name;
    btn.onclick = async () => {
      await post('/api/presets/' + encodeURIComponent(name) + '/apply', {});
      building = true;
      buildJoints();
      building = false;
    };
    presetList.appendChild(btn);
  });

  Object.keys(sequences).forEach((name) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'chip' + (state.sequence && state.sequence.name === name ? ' active' : '');
    btn.textContent = sequences[name].label || name;
    btn.onclick = () => post('/api/sequences/' + encodeURIComponent(name) + '/run', {});
    sequenceList.appendChild(btn);
  });

  document.getElementById('maxOffset').value = state.config.max_offset_us;
  document.getElementById('cut').checked = !!state.config.cut_signal;
  document.getElementById('encoderNote').textContent =
    (state.config.encoders && state.config.encoders.note) ||
    'Encoders are not wired yet; limit switches can still hard-stop a joint.';
}

function bindHold(btn, ch, dir) {
  let timer = null, holding = false;

  const startHold = (e) => {
    e.preventDefault();
    if (holding) return;
    holding = true;
    try { btn.setPointerCapture(e.pointerId); } catch (_) {}
    setButtonState(ch, dir);
    post('/api/run', { ch, dir, latch: false });
    timer = setInterval(() => post('/api/run', { ch, dir, latch: false }), HOLD_INTERVAL);
  };

  const endHold = () => {
    if (!holding) return;
    holding = false;
    clearInterval(timer);
    setButtonState(ch, null);
    post('/api/stop', { ch });
  };

  const tapLatch = (e) => {
    e.preventDefault();
    if (active[ch] === dir) {
      setButtonState(ch, null);
      post('/api/stop', { ch });
      return;
    }
    setButtonState(ch, dir);
    post('/api/run', { ch, dir, latch: true });
  };

  btn.addEventListener('pointerdown', (e) => {
    if (latchMode) tapLatch(e);
    else startHold(e);
  });
  btn.addEventListener('pointerup', () => { if (!latchMode) endHold(); });
  btn.addEventListener('pointercancel', () => { if (!latchMode) endHold(); });
  btn.addEventListener('lostpointercapture', () => { if (!latchMode) endHold(); });
  btn.addEventListener('contextmenu', (e) => e.preventDefault());
}

function makeStepper(label, ch, key, value, min, max, getStop) {
  let current = value;
  const row = document.createElement('div');
  row.className = 'pulse-row';
  const top = document.createElement('div');
  top.className = 'pulse-row-top';
  const title = document.createElement('strong');
  title.textContent = label;
  const hint = document.createElement('span');
  hint.className = 'pulse-hint';
  top.append(title, hint);

  const stepper = document.createElement('div');
  stepper.className = 'stepper';
  const input = document.createElement('input');
  input.type = 'number';
  input.min = min;
  input.max = max;
  input.step = 10;
  input.value = current;
  input.inputMode = 'numeric';

  function refreshHint() {
    if (key === 'stop') {
      hint.textContent = 'center / no spin target';
      return;
    }
    const delta = current - getStop();
    const sign = delta > 0 ? '+' : '';
    hint.textContent = sign + delta + ' µs from Stop · ' + speedLabel(delta);
  }

  function commit(next) {
    next = Math.max(min, Math.min(max, Math.round(next / 5) * 5));
    current = next;
    input.value = current;
    refreshHint();
    post('/api/config', { ch, [key]: current });
  }

  function mkBtn(text, delta) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = text;
    b.addEventListener('click', () => commit(current + delta));
    return b;
  }

  stepper.append(mkBtn('−50', -50), mkBtn('−10', -10), input, mkBtn('+10', 10), mkBtn('+50', 50));
  input.addEventListener('change', () => {
    const v = parseInt(input.value, 10);
    if (isNaN(v)) { input.value = current; return; }
    commit(v);
  });

  row.append(top, stepper);
  refreshHint();
  row.setStopAware = refreshHint;
  row.getValue = () => current;
  return row;
}

function buildJoints() {
  const cards = document.getElementById('cards');
  cards.replaceChildren();
  const cfg = state.config;
  const labels = cfg.labels || {};

  state.channels.forEach((ch) => {
    const c = cfg.channels[String(ch)];
    const joint = document.createElement('section');
    joint.className = 'joint';
    joint.dataset.joint = ch;

    const head = document.createElement('div');
    head.className = 'joint-head';
    const title = document.createElement('h2');
    title.textContent = labels[String(ch)] || ('Channel ' + ch);
    const meta = document.createElement('div');
    meta.className = 'joint-meta';
    meta.innerHTML = '<span class="ch-tag">CH ' + ch + '</span><span class="run-tag" data-run-tag="' + ch + '">idle</span>';
    head.append(title, meta);

    const btns = document.createElement('div');
    btns.className = 'btns';
    const back = document.createElement('button');
    back.type = 'button';
    back.dataset.ch = ch;
    back.dataset.dir = 'back';
    back.textContent = '\u25C0 Back';
    const forth = document.createElement('button');
    forth.type = 'button';
    forth.dataset.ch = ch;
    forth.dataset.dir = 'forth';
    forth.textContent = 'Forth \u25B6';
    btns.append(back, forth);
    bindHold(back, ch, 'back');
    bindHold(forth, ch, 'forth');

    const opts = document.createElement('div');
    opts.className = 'joint-opts';
    const nameField = document.createElement('label');
    nameField.className = 'field';
    nameField.textContent = 'Joint name';
    const nameInput = document.createElement('input');
    nameInput.type = 'text';
    nameInput.maxLength = 32;
    nameInput.value = labels[String(ch)] || '';
    nameInput.addEventListener('change', () => {
      post('/api/config', { ch, label: nameInput.value }).then(() => {
        if (state && state.config) title.textContent = state.config.labels[String(ch)] || nameInput.value;
      });
    });
    nameField.appendChild(nameInput);

    const rev = document.createElement('label');
    rev.className = 'check';
    const revInput = document.createElement('input');
    revInput.type = 'checkbox';
    revInput.checked = !!(cfg.reversed && cfg.reversed[String(ch)]);
    revInput.addEventListener('change', () => post('/api/config', { ch, reversed: revInput.checked }));
    rev.append(revInput, document.createTextNode(' Reverse direction'));
    opts.append(nameField, rev);

    const cal = document.createElement('details');
    cal.className = 'cal';
    const summary = document.createElement('summary');
    summary.textContent = 'Calibrate speed pulses';
    const help = document.createElement('p');
    help.className = 'cal-help';
    help.textContent = 'Stop is “don’t spin.” Soft max offset caps how far Back/Forth can sit from Stop.';

    let stopVal = c.stop;
    const getStop = () => stopVal;
    const pulseGrid = document.createElement('div');
    pulseGrid.className = 'pulse-grid';
    const backRow = makeStepper('Back', ch, 'back', c.back, state.min_us, state.max_us, getStop);
    const forthRow = makeStepper('Forth', ch, 'forth', c.forth, state.min_us, state.max_us, getStop);
    const stopRow = makeStepper('Stop', ch, 'stop', c.stop, state.min_us, state.max_us, getStop);
    const originalStopCommit = stopRow.querySelector('input');
    originalStopCommit.addEventListener('change', () => {
      stopVal = parseInt(originalStopCommit.value, 10) || stopVal;
      backRow.setStopAware();
      forthRow.setStopAware();
    });
    // Keep stopVal in sync when using stepper buttons on Stop
    const stopButtons = stopRow.querySelectorAll('button');
    stopButtons.forEach((b) => b.addEventListener('click', () => {
      setTimeout(() => {
        stopVal = stopRow.getValue();
        backRow.setStopAware();
        forthRow.setStopAware();
      }, 0);
    }));

    pulseGrid.append(backRow, stopRow, forthRow);
    cal.append(summary, help, pulseGrid);
    joint.append(head, btns, opts, cal);
    cards.appendChild(joint);

    if (state.running && state.running[String(ch)]) {
      setButtonState(ch, state.running[String(ch)]);
    }
  });
}

function cameraStreamUrl() {
  return '/api/camera/stream?token=' + encodeURIComponent(token) + '&t=' + Date.now();
}

function renderCamera(cam) {
  const panel = document.getElementById('cameraPanel');
  const note = document.getElementById('cameraNote');
  const startBtn = document.getElementById('cameraStart');
  const stopBtn = document.getElementById('cameraStop');
  const snapBtn = document.getElementById('cameraSnap');
  const placeholder = document.getElementById('cameraPlaceholder');
  if (!panel || !cam) return;

  const available = !!cam.available;
  panel.classList.toggle('is-unavailable', !available);

  if (!available) {
    if (note) {
      note.textContent = cam.error
        || 'No camera — install python3-picamera2 and check the CSI ribbon.';
    }
    if (startBtn) startBtn.disabled = true;
    if (stopBtn) stopBtn.disabled = true;
    if (snapBtn) snapBtn.disabled = true;
    const feed = document.getElementById('cameraFeed');
    if (feed) {
      feed.removeAttribute('src');
      feed.hidden = true;
    }
    if (placeholder) {
      placeholder.hidden = false;
      placeholder.textContent = 'Camera unavailable';
    }
    return;
  }

  const size = (cam.size && cam.size.join('×')) || '640×480';
  if (note) {
    note.textContent = cam.streaming
      ? ('Live ' + size + ' @ ~' + (cam.fps || 12) + ' fps')
      : ('Ready ' + size + ' — press Start for live view');
  }
  if (snapBtn) snapBtn.disabled = false;

  const feed = document.getElementById('cameraFeed');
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
      placeholder.textContent = 'Feed stopped';
    }
  }
}

function applyState(data) {
  const prevChannels = state && JSON.stringify(state.config && state.config.channels);
  state = Object.assign({}, state || {}, data);
  if (data.config) state.config = data.config;
  renderHardware(state.hardware);
  renderCamera(state.camera);
  renderStatusStrip();
  renderTools();

  (state.channels || []).forEach((ch) => {
    const joint = document.querySelector('[data-joint="' + ch + '"]');
    const hit = state.feedback && state.feedback.limits && state.feedback.limits.triggered[String(ch)];
    if (joint) joint.classList.toggle('limit-hit', !!hit);
    const dir = state.running[String(ch)];
    if (!building) setButtonState(ch, dir || null);
  });

  // Rebuild joints only when channel pulse map identity changes from preset apply etc.
  const nextChannels = JSON.stringify(state.config && state.config.channels);
  if (!building && prevChannels && nextChannels !== prevChannels) {
    const cards = document.getElementById('cards');
    if (cards && cards.children.length) {
      // Update labels/reverse checkboxes lightly; full rebuild on unlock / preset
    }
  }
}

function showGate(msg) {
  gateEl.classList.add('open');
  appEl.classList.remove('open');
  setStatus(msg || '');
  stopPolling();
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
    api('/api/status').catch(() => setStatus('Connection problem: hold-mode servos stop automatically.'));
  }, STATUS_INTERVAL);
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
    building = true;
    applyState(info);
    document.getElementById('latch').checked = latchMode;
    updateModeHint();
    buildJoints();
    building = false;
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
  Object.keys(active).forEach((ch) => setButtonState(Number(ch), null));
  post('/api/stop', { all: true, estop: true });
});
document.getElementById('cut').addEventListener('change', (e) => post('/api/config', { cut_signal: e.target.checked }));
document.getElementById('latch').addEventListener('change', (e) => {
  latchMode = e.target.checked;
  sessionStorage.setItem(LATCH_KEY, latchMode ? '1' : '0');
  updateModeHint();
  if (!latchMode) {
    Object.keys(active).forEach((ch) => setButtonState(Number(ch), null));
    post('/api/stop', { all: true });
  }
});
document.getElementById('theme').addEventListener('change', (e) => applyTheme(e.target.value));
document.getElementById('presetSave').addEventListener('click', async () => {
  const name = (document.getElementById('presetName').value || 'custom').trim().slice(0, 40);
  await post('/api/presets/' + encodeURIComponent(name) + '/save', { label: name });
});
document.getElementById('sequenceStop').addEventListener('click', () => post('/api/sequences/stop', {}));
document.getElementById('maxOffset').addEventListener('change', (e) => {
  post('/api/config', { max_offset_us: parseInt(e.target.value, 10) });
});
document.getElementById('selfTest').addEventListener('click', async () => {
  if (!confirm('Run a short twitch on every joint?')) return;
  setStatus('Running self-test…');
  try {
    const data = await api('/api/selftest', { method: 'POST', body: {} });
    setStatus(data.ok ? 'Self-test finished.' : (data.error || 'Self-test failed'));
  } catch (err) {
    setStatus(err.message || 'Self-test failed');
  }
});

document.getElementById('cameraStart').addEventListener('click', async () => {
  setStatus('Starting camera…');
  try {
    const data = await api('/api/camera/start', { method: 'POST', body: {} });
    const feed = document.getElementById('cameraFeed');
    const placeholder = document.getElementById('cameraPlaceholder');
    if (feed) {
      feed.hidden = false;
      feed.src = cameraStreamUrl();
    }
    if (placeholder) placeholder.hidden = true;
    setStatus(data.ok ? 'Camera live.' : (data.error || 'Camera start failed'));
  } catch (err) {
    setStatus(err.message || 'Camera start failed');
  }
});

document.getElementById('cameraStop').addEventListener('click', async () => {
  try {
    await api('/api/camera/stop', { method: 'POST', body: {} });
    const feed = document.getElementById('cameraFeed');
    if (feed) {
      feed.removeAttribute('src');
      feed.hidden = true;
    }
    const placeholder = document.getElementById('cameraPlaceholder');
    if (placeholder) {
      placeholder.hidden = false;
      placeholder.textContent = 'Feed stopped';
    }
    setStatus('Camera stopped.');
  } catch (err) {
    setStatus(err.message || 'Camera stop failed');
  }
});

document.getElementById('cameraSnap').addEventListener('click', async () => {
  setStatus('Capturing snapshot…');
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

applyTheme(localStorage.getItem(THEME_KEY) || 'system');

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

if (token) unlock(token);
else showGate('');
