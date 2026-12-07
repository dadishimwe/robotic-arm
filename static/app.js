const HOLD_INTERVAL = 200;
const TOKEN_KEY = 'servo_token';
const LATCH_KEY = 'servo_latch';
const statusEl = document.getElementById('status');
const gateEl = document.getElementById('gate');
const appEl = document.getElementById('app');
const hwBanner = document.getElementById('hwBanner');
const modeHint = document.getElementById('modeHint');
let token = sessionStorage.getItem(TOKEN_KEY) || '';
let latchMode = sessionStorage.getItem(LATCH_KEY) === '1';
let hardware = { connected: false, address: '0x40', error: null, demo_mode: true };
const active = {}; // ch -> 'back' | 'forth' | null

function setStatus(msg) { statusEl.textContent = msg || ''; }

function updateModeHint() {
  modeHint.textContent = latchMode
    ? 'Lock on · tap a direction to run, tap again to stop'
    : 'Hold to move · release to stop';
}

function renderHardware(hw) {
  hardware = hw || hardware;
  if (hardware.connected) {
    hwBanner.className = 'banner ok show';
    hwBanner.innerHTML = '<div><strong>PCA9685 connected</strong>I2C device found at '
      + hardware.address + '.</div>';
    return;
  }
  hwBanner.className = 'banner warn show';
  const err = hardware.error || ('No I2C device at address: ' + hardware.address);
  hwBanner.innerHTML = ''
    + '<div><strong>No PCA9685 detected</strong>'
    + 'UI is in demo mode. Motors will not move until the board is connected at '
    + hardware.address + '.<br><span style="opacity:.85">' + err + '</span></div>'
    + '<button type="button" id="retryHw">Retry connect</button>';
  const btn = document.getElementById('retryHw');
  if (btn) btn.addEventListener('click', retryHardware);
}

async function retryHardware() {
  const r = await fetch('/api/hardware/retry', {
    method: 'POST',
    headers: { 'X-Servo-Token': token, 'Content-Type': 'application/json' },
    body: '{}',
  });
  if (r.status === 401) {
    showGate('Wrong or missing token.');
    return;
  }
  const data = await r.json();
  renderHardware(data.hardware);
  setStatus(data.ok ? '' : 'Still no PCA9685 — check wiring and i2cdetect.');
}

function post(url, body) {
  return fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Servo-Token': token,
    },
    body: JSON.stringify(body),
  }).then(async r => {
    if (r.status === 401) throw new Error('unauthorized');
    const data = await r.json().catch(() => ({}));
    if (data.hardware) renderHardware(data.hardware);
    if (!r.ok) throw new Error(data.error || 'request failed');
    if (!statusEl.textContent.startsWith('Still no')) setStatus('');
    return data;
  }).catch(err => {
    if (err && err.message === 'unauthorized') {
      sessionStorage.removeItem(TOKEN_KEY);
      token = '';
      showGate('Wrong or missing token.');
      return;
    }
    setStatus('Connection problem: hold-mode servos stop automatically.');
  });
}

function setButtonState(ch, dir) {
  active[ch] = dir;
  document.querySelectorAll('[data-ch="' + ch + '"]').forEach(btn => {
    btn.classList.toggle('on', dir && btn.dataset.dir === dir);
  });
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

function bindHold(btn, ch, dir) {
  let timer = null, holding = false;

  const startHold = (e) => {
    e.preventDefault();
    if (holding) return;
    holding = true;
    try { btn.setPointerCapture(e.pointerId); } catch (_) {}
    setButtonState(ch, dir);
    post('/api/run', {ch, dir, latch: false});
    timer = setInterval(() => post('/api/run', {ch, dir, latch: false}), HOLD_INTERVAL);
  };

  const endHold = () => {
    if (!holding) return;
    holding = false;
    clearInterval(timer);
    setButtonState(ch, null);
    post('/api/stop', {ch});
  };

  const tapLatch = (e) => {
    e.preventDefault();
    if (active[ch] === dir) {
      setButtonState(ch, null);
      post('/api/stop', {ch});
      return;
    }
    setButtonState(ch, dir);
    post('/api/run', {ch, dir, latch: true});
  };

  btn.addEventListener('pointerdown', (e) => {
    if (latchMode) {
      tapLatch(e);
      return;
    }
    startHold(e);
  });
  btn.addEventListener('pointerup', () => { if (!latchMode) endHold(); });
  btn.addEventListener('pointercancel', () => { if (!latchMode) endHold(); });
  btn.addEventListener('lostpointercapture', () => { if (!latchMode) endHold(); });
  btn.addEventListener('contextmenu', e => e.preventDefault());
}

function makeStepper(label, ch, key, value, stopValue, min, max, onStopChange) {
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
    const stop = typeof onStopChange === 'function' ? onStopChange() : stopValue;
    const delta = current - stop;
    const sign = delta > 0 ? '+' : '';
    hint.textContent = sign + delta + ' µs from Stop · ' + speedLabel(delta);
  }

  function commit(next) {
    next = Math.max(min, Math.min(max, Math.round(next / 5) * 5));
    current = next;
    input.value = current;
    refreshHint();
    post('/api/config', {ch, [key]: current});
    if (key === 'stop' && typeof onStopChange === 'function') onStopChange(current, true);
  }

  function mkBtn(text, delta) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = text;
    b.addEventListener('click', () => commit(current + delta));
    return b;
  }

  stepper.append(
    mkBtn('−50', -50),
    mkBtn('−10', -10),
    input,
    mkBtn('+10', 10),
    mkBtn('+50', 50),
  );

  input.addEventListener('change', () => {
    const v = parseInt(input.value, 10);
    if (isNaN(v)) { input.value = current; return; }
    commit(v);
  });

  row.append(top, stepper);
  refreshHint();
  row.refreshHint = refreshHint;
  row.getValue = () => current;
  row.setStopAware = refreshHint;
  return row;
}

function showGate(msg) {
  gateEl.classList.add('open');
  appEl.classList.remove('open');
  setStatus(msg || '');
}

function showApp() {
  gateEl.classList.remove('open');
  appEl.classList.add('open');
  setStatus('');
}

function buildUI(info) {
  const cards = document.getElementById('cards');
  cards.replaceChildren();
  document.getElementById('cut').checked = info.config.cut_signal;
  document.getElementById('latch').checked = latchMode;
  updateModeHint();
  renderHardware(info.hardware);
  const labels = info.labels || {};

  info.channels.forEach(ch => {
    const c = info.config.channels[String(ch)];
    const name = labels[String(ch)] || ('Channel ' + ch);
    const joint = document.createElement('section');
    joint.className = 'joint';

    const head = document.createElement('div');
    head.className = 'joint-head';
    head.innerHTML = '<h2></h2><span class="ch-tag"></span>';
    head.querySelector('h2').textContent = name;
    head.querySelector('.ch-tag').textContent = 'CH ' + ch;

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
    if (info.running && info.running[String(ch)]) {
      setButtonState(ch, info.running[String(ch)]);
    }

    const cal = document.createElement('details');
    cal.className = 'cal';
    const summary = document.createElement('summary');
    summary.textContent = 'Calibrate speed pulses';
    const help = document.createElement('p');
    help.className = 'cal-help';
    help.textContent = 'Stop is “don’t spin.” Back/Forth are speeds away from Stop. '
      + 'A change of ~10 µs is tiny; ~30–50 µs is usually noticeable; 100+ µs is clearly faster.';

    let stopVal = c.stop;
    const pulseGrid = document.createElement('div');
    pulseGrid.className = 'pulse-grid';

    const getStop = () => stopVal;
    const backRow = makeStepper('Back', ch, 'back', c.back, stopVal, info.min_us, info.max_us, getStop);
    const forthRow = makeStepper('Forth', ch, 'forth', c.forth, stopVal, info.min_us, info.max_us, getStop);
    const stopRow = makeStepper('Stop', ch, 'stop', c.stop, stopVal, info.min_us, info.max_us, (v, isSet) => {
      if (isSet) {
        stopVal = v;
        backRow.setStopAware();
        forthRow.setStopAware();
      }
      return stopVal;
    });

    pulseGrid.append(backRow, stopRow, forthRow);
    cal.append(summary, help, pulseGrid);

    joint.append(head, btns, cal);
    cards.appendChild(joint);
  });
}

async function unlock(nextToken) {
  token = (nextToken || '').trim();
  if (!token) {
    showGate('Token required.');
    return;
  }
  const r = await fetch('/api/config', {headers: {'X-Servo-Token': token}});
  if (r.status === 401) {
    sessionStorage.removeItem(TOKEN_KEY);
    token = '';
    showGate('Wrong token.');
    return;
  }
  if (!r.ok) {
    showGate('Could not reach the server.');
    return;
  }
  sessionStorage.setItem(TOKEN_KEY, token);
  const info = await r.json();
  buildUI(info);
  showApp();
}

document.getElementById('unlock').addEventListener('click', () => {
  unlock(document.getElementById('token').value);
});
document.getElementById('token').addEventListener('keydown', e => {
  if (e.key === 'Enter') unlock(document.getElementById('token').value);
});
document.getElementById('stopall').addEventListener('click', () => {
  Object.keys(active).forEach(ch => setButtonState(Number(ch), null));
  post('/api/stop', {all: true});
});
document.getElementById('cut').addEventListener('change', e => post('/api/config', {cut_signal: e.target.checked}));
document.getElementById('latch').addEventListener('change', e => {
  latchMode = e.target.checked;
  sessionStorage.setItem(LATCH_KEY, latchMode ? '1' : '0');
  updateModeHint();
  // Leaving lock mode: stop anything that was latched running.
  if (!latchMode) {
    Object.keys(active).forEach(ch => setButtonState(Number(ch), null));
    post('/api/stop', {all: true});
  }
});

if (token) {
  unlock(token);
} else {
  showGate('');
}
