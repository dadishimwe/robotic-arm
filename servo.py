"""
Web control panel for continuous-rotation servos on a PCA9685.

Install:   sudo apt install -y python3-flask      (or: pip3 install flask --break-system-packages)
Run:       python3 servo.py
Open:      http://<pi-ip-address>:5000   (find the address with: hostname -I)

Hold a button to move a servo; let go and it stops. Enable Lock controls to tap
once to run and tap again to stop. If the browser disconnects or the phone locks
while holding (not locked), the server stops the servo after 0.6 s.
Settings are saved to servo_config.json next to this file.

If the PCA9685 is missing, the web UI still starts and shows a hardware warning.

Auth: set SERVO_TOKEN in the environment, or a token is created in servo_token.txt
on first run. Enter that token once in the browser (stored for the tab session).
"""
import json
import os
import secrets
import tempfile
import threading
import time

from flask import Flask, Response, jsonify, request

# Channel index -> joint label (edit names to match your arm)
JOINTS = {
    0: "Base",
    1: "Shoulder",
    2: "Elbow",
    3: "Wrist",
    4: "Gripper",
}
CHANNELS = list(JOINTS.keys())

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "servo_config.json")
TOKEN_FILE = os.path.join(BASE_DIR, "servo_token.txt")
HEARTBEAT_TIMEOUT = 0.6  # seconds without a "still held" message before auto-stop
MIN_US, MAX_US = 500, 2500  # accepted pulse range
PCA_ADDRESS = 0x40

cfg = None
lock = threading.Lock()
running = {ch: None for ch in CHANNELS}
latched = {ch: False for ch in CHANNELS}
last_beat = {ch: 0.0 for ch in CHANNELS}
pca = None
hardware = {
    "connected": False,
    "address": f"0x{PCA_ADDRESS:02x}",
    "error": "Hardware not initialized yet",
}
API_TOKEN = None

app = Flask(__name__)


def default_config():
    return {
        "cut_signal": False,
        "channels": {str(ch): {"back": 1500, "stop": 1600, "forth": 1800} for ch in CHANNELS},
    }


def load_config():
    loaded = default_config()
    try:
        with open(CONFIG_FILE) as f:
            saved = json.load(f)
        loaded["cut_signal"] = bool(saved.get("cut_signal", False))
        for ch in CHANNELS:
            ch_cfg = saved.get("channels", {}).get(str(ch), {})
            for key in ("back", "stop", "forth"):
                if key in ch_cfg:
                    val = int(ch_cfg[key])
                    if MIN_US <= val <= MAX_US:
                        loaded["channels"][str(ch)][key] = val
    except (FileNotFoundError, ValueError, TypeError, OSError):
        pass
    return loaded


def save_config():
    """Atomically write config so a power cut mid-write cannot corrupt the file."""
    data = json.dumps(cfg, indent=2)
    fd, tmp_path = tempfile.mkstemp(dir=BASE_DIR, prefix=".servo_config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, CONFIG_FILE)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_or_create_token():
    env = os.environ.get("SERVO_TOKEN", "").strip()
    if env:
        return env
    try:
        with open(TOKEN_FILE) as f:
            token = f.read().strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(16)
    with open(TOKEN_FILE, "w") as f:
        f.write(token + "\n")
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass
    return token


def set_hardware_status(connected, error=None):
    hardware["connected"] = bool(connected)
    hardware["address"] = f"0x{PCA_ADDRESS:02x}"
    hardware["error"] = None if connected else (error or "PCA9685 not found")


def init_hardware():
    """Try to open the PCA9685. On failure, keep running in UI-only mode."""
    global pca
    with lock:
        if pca is not None:
            try:
                pca.deinit()
            except Exception:
                pass
            pca = None

    try:
        import board
        import busio
        from adafruit_pca9685 import PCA9685

        i2c = busio.I2C(board.SCL, board.SDA)
        device = PCA9685(i2c, address=PCA_ADDRESS)
        device.frequency = 50
        with lock:
            pca = device
            set_hardware_status(True)
        return True
    except Exception as exc:
        with lock:
            pca = None
            set_hardware_status(False, str(exc))
        return False


def set_us(ch, us):
    """Drive a channel if hardware is present. Safe no-op otherwise."""
    if pca is None:
        return
    us = max(MIN_US, min(MAX_US, int(us)))
    pca.channels[ch].duty_cycle = int((us / 20000) * 65535)


def cut_channel(ch):
    if pca is None:
        return
    pca.channels[ch].duty_cycle = 0


def release(ch):
    """Stop the servo. Call with the lock held."""
    running[ch] = None
    latched[ch] = False
    if cfg["cut_signal"]:
        cut_channel(ch)
    else:
        set_us(ch, cfg["channels"][str(ch)]["stop"])


def watchdog():
    while True:
        time.sleep(0.1)
        now = time.monotonic()
        with lock:
            for ch in CHANNELS:
                if running[ch] and not latched[ch] and now - last_beat[ch] > HEARTBEAT_TIMEOUT:
                    release(ch)


def require_token():
    provided = request.headers.get("X-Servo-Token") or request.args.get("token") or ""
    if not secrets.compare_digest(provided, API_TOKEN):
        return jsonify(error="unauthorized"), 401
    return None


def parse_json():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("expected JSON object")
    return data


def hardware_payload():
    return {
        "connected": hardware["connected"],
        "address": hardware["address"],
        "error": hardware["error"],
        "demo_mode": not hardware["connected"],
    }


@app.before_request
def check_api_auth():
    if request.path.startswith("/api/"):
        return require_token()


@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")


@app.get("/api/config")
def api_get_config():
    with lock:
        return jsonify(
            channels=CHANNELS,
            labels={str(ch): JOINTS[ch] for ch in CHANNELS},
            config=cfg,
            min_us=MIN_US,
            max_us=MAX_US,
            hardware=hardware_payload(),
            running={str(ch): running[ch] for ch in CHANNELS},
            latched={str(ch): latched[ch] for ch in CHANNELS},
        )


@app.post("/api/hardware/retry")
def api_hardware_retry():
    ok = init_hardware()
    with lock:
        if ok:
            for c in CHANNELS:
                if running[c] is None:
                    release(c)
        return jsonify(ok=ok, hardware=hardware_payload())


@app.post("/api/config")
def api_set_config():
    try:
        data = parse_json()
        with lock:
            if "cut_signal" in data:
                cfg["cut_signal"] = bool(data["cut_signal"])
                for c in CHANNELS:
                    if running[c] is None:
                        release(c)
            if "ch" in data:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                for key in ("back", "stop", "forth"):
                    if key in data:
                        val = int(data[key])
                        if not MIN_US <= val <= MAX_US:
                            raise ValueError("pulse out of range")
                        cfg["channels"][str(ch)][key] = val
                if running[ch] is None:
                    release(ch)
                elif running[ch] in ("back", "forth"):
                    set_us(ch, cfg["channels"][str(ch)][running[ch]])
            save_config()
        return jsonify(ok=True, hardware=hardware_payload())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/run")
def api_run():
    try:
        data = parse_json()
        ch, direction = int(data["ch"]), data["dir"]
        if ch not in CHANNELS or direction not in ("back", "forth"):
            raise ValueError("bad request")
        use_latch = bool(data.get("latch"))
        with lock:
            running[ch] = direction
            latched[ch] = use_latch
            last_beat[ch] = time.monotonic()
            set_us(ch, cfg["channels"][str(ch)][direction])
        return jsonify(ok=True, hardware=hardware_payload(), demo_mode=not hardware["connected"])
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/stop")
def api_stop():
    try:
        data = parse_json()
        with lock:
            if data.get("all"):
                for c in CHANNELS:
                    release(c)
            else:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                release(ch)
        return jsonify(ok=True, hardware=hardware_payload())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Arm Control</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #f4f6f8;
    --panel: #ffffff;
    --ink: #15202b;
    --muted: #5b6b7c;
    --line: #c9d2dc;
    --accent: #0f7a5a;
    --accent-ink: #ffffff;
    --danger: #c62828;
    --danger-ink: #ffffff;
    --warn-bg: #fff4e5;
    --warn-ink: #8a4b00;
    --warn-line: #f0c58a;
    --ok-bg: #e7f6ef;
    --ok-ink: #0f5a40;
    --ok-line: #9fd5bf;
    --shadow: 0 1px 2px #15202b14, 0 8px 24px #15202b0f;
    --radius: 14px;
    --pad: clamp(12px, 2.5vw, 20px);
    --touch: 52px;
    font-family: "Segoe UI", ui-sans-serif, system-ui, sans-serif;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #0f141a;
      --panel: #1a222c;
      --ink: #e8eef4;
      --muted: #9aabc0;
      --line: #2d3a48;
      --warn-bg: #2a2114;
      --warn-ink: #ffd59a;
      --warn-line: #6a4e22;
      --ok-bg: #14241d;
      --ok-ink: #9fe0c4;
      --ok-line: #2d5a45;
      --shadow: 0 1px 2px #0008, 0 10px 28px #0005;
    }
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; min-height: 100%; }
  body {
    color: var(--ink);
    background:
      radial-gradient(1200px 500px at 10% -10%, #0f7a5a22, transparent 55%),
      radial-gradient(900px 420px at 100% 0%, #1b4f7220, transparent 50%),
      var(--bg);
    padding: var(--pad);
    padding-bottom: calc(var(--pad) + env(safe-area-inset-bottom, 0px));
  }
  .shell { width: min(1100px, 100%); margin-inline: auto; }
  h1 { font-size: clamp(1.25rem, 2.5vw, 1.6rem); margin: 0; letter-spacing: -0.02em; }
  .sub { margin: 4px 0 0; color: var(--muted); font-size: 0.9rem; }
  .note { font-size: 0.82rem; color: var(--muted); line-height: 1.45; }
  #status {
    margin-top: 12px;
    min-height: 1.2em;
    font-size: 0.88rem;
    color: var(--danger);
  }

  #gate, #app { display: none; }
  #gate.open, #app.open { display: block; }

  .panel {
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: var(--radius);
    box-shadow: var(--shadow);
    padding: var(--pad);
  }

  .banner {
    display: none;
    margin-bottom: 12px;
    padding: 12px 14px;
    border-radius: var(--radius);
    border: 1px solid var(--line);
    font-size: 0.92rem;
    line-height: 1.4;
  }
  .banner.show { display: flex; gap: 12px; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; }
  .banner.warn { background: var(--warn-bg); color: var(--warn-ink); border-color: var(--warn-line); }
  .banner.ok { background: var(--ok-bg); color: var(--ok-ink); border-color: var(--ok-line); }
  .banner strong { display: block; margin-bottom: 2px; }
  .banner button {
    touch-action: auto;
    min-height: 40px;
    padding: 0 14px;
    white-space: nowrap;
  }

  .toolbar {
    position: sticky;
    top: 0;
    z-index: 20;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 14px;
    padding: 12px;
    background: color-mix(in srgb, var(--panel) 92%, transparent);
    border: 1px solid var(--line);
    border-radius: var(--radius);
    backdrop-filter: blur(10px);
  }
  .toolbar-left { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .toolbar-right {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 0.88rem;
    color: var(--muted);
    user-select: none;
  }

  button {
    font: inherit;
    border-radius: 12px;
    border: 1px solid var(--line);
    background: color-mix(in srgb, var(--panel) 80%, var(--ink) 8%);
    color: var(--ink);
    cursor: pointer;
    touch-action: none;
    user-select: none;
    -webkit-user-select: none;
    -webkit-touch-callout: none;
  }
  button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  button.on { background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
  button.stopall {
    background: var(--danger);
    border-color: var(--danger);
    color: var(--danger-ink);
    font-weight: 700;
    min-height: var(--touch);
    padding: 0 18px;
    touch-action: auto;
    letter-spacing: 0.02em;
  }

  .gate-row {
    display: flex;
    gap: 10px;
    align-items: end;
    flex-wrap: wrap;
    margin-top: 14px;
  }
  .gate-row label { flex: 1; min-width: min(100%, 220px); }
  .gate-row button {
    touch-action: auto;
    min-height: var(--touch);
    padding: 0 18px;
    background: var(--accent);
    border-color: var(--accent);
    color: var(--accent-ink);
    font-weight: 600;
  }

  label.field {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 0.8rem;
    color: var(--muted);
  }
  input[type=number], input[type=password] {
    font: inherit;
    font-size: 1rem;
    color: var(--ink);
    background: color-mix(in srgb, var(--panel) 70%, var(--bg));
    border: 1px solid var(--line);
    border-radius: 10px;
    padding: 10px 12px;
    width: 100%;
    min-height: 44px;
  }

  .grid {
    display: grid;
    grid-template-columns: 1fr;
    gap: 12px;
  }
  @media (min-width: 720px) {
    .grid { grid-template-columns: 1fr 1fr; }
  }
  @media (min-width: 1020px) {
    .joint:last-child:nth-child(odd) { grid-column: 1 / -1; }
  }

  .joint {
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: var(--radius);
    box-shadow: var(--shadow);
    padding: 14px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .joint-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
  }
  .joint-head h2 {
    margin: 0;
    font-size: 1.05rem;
    letter-spacing: -0.01em;
  }
  .ch-tag {
    font-size: 0.75rem;
    color: var(--muted);
    white-space: nowrap;
  }
  .btns {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
  }
  .btns button {
    min-height: var(--touch);
    font-size: 1.05rem;
    font-weight: 600;
  }
  details.cal {
    border-top: 1px solid var(--line);
    padding-top: 10px;
  }
  details.cal > summary {
    cursor: pointer;
    color: var(--muted);
    font-size: 0.85rem;
    list-style: none;
    user-select: none;
  }
  details.cal > summary::-webkit-details-marker { display: none; }
  details.cal > summary::before { content: "▸ "; }
  details.cal[open] > summary::before { content: "▾ "; }

  .pulse-grid {
    display: grid;
    gap: 12px;
    margin-top: 12px;
  }
  .pulse-row {
    display: grid;
    gap: 8px;
    padding: 10px;
    border: 1px solid var(--line);
    border-radius: 12px;
    background: color-mix(in srgb, var(--panel) 85%, var(--bg));
  }
  .pulse-row-top {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    align-items: baseline;
  }
  .pulse-row-top strong { font-size: 0.92rem; color: var(--ink); }
  .pulse-hint { font-size: 0.78rem; color: var(--muted); }
  .stepper {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, auto)) minmax(0, 1fr) repeat(2, minmax(0, auto));
    gap: 6px;
    align-items: center;
  }
  .stepper button {
    touch-action: auto;
    min-height: 44px;
    min-width: 44px;
    padding: 0 8px;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
  }
  .stepper input {
    text-align: center;
    font-variant-numeric: tabular-nums;
    font-weight: 600;
  }
  .cal-help {
    margin: 0;
    font-size: 0.8rem;
    color: var(--muted);
    line-height: 1.45;
  }
  .footer-note { margin-top: 14px; }
  @media (max-width: 420px) {
    .toolbar { position: static; }
    .stepper {
      grid-template-columns: repeat(2, 1fr);
    }
    .stepper input { grid-column: 1 / -1; order: -1; }
  }
</style>
</head>
<body>
<div class="shell">
  <div id="gate" class="open panel">
    <h1>Arm Control</h1>
    <p class="sub">Enter the access token from the Pi console or servo_token.txt.</p>
    <div class="gate-row">
      <label class="field">Token
        <input type="password" id="token" autocomplete="current-password">
      </label>
      <button id="unlock" type="button">Unlock</button>
    </div>
  </div>

  <div id="app">
    <div id="hwBanner" class="banner" role="status"></div>
    <div class="toolbar">
      <div class="toolbar-left">
        <h1>Arm Control</h1>
        <p class="sub" id="modeHint">Hold to move · release to stop</p>
      </div>
      <div class="toolbar-right">
        <label class="check">
          <input type="checkbox" id="latch">
          Lock controls
        </label>
        <label class="check">
          <input type="checkbox" id="cut">
          Cut signal when stopped
        </label>
        <button class="stopall" id="stopall" type="button">STOP ALL</button>
      </div>
    </div>
    <div class="grid" id="cards"></div>
    <p class="note footer-note">
      Pulses are in microseconds. For continuous-rotation servos, values near the Stop
      pulse crawl slowly; about 30–100 µs away is usually a clear speed change. Farther
      from Stop = faster. If a direction feels reversed, swap Back and Forth.
    </p>
  </div>
  <div id="status"></div>
</div>

<script>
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
    back.textContent = '\\u25C0 Back';
    const forth = document.createElement('button');
    forth.type = 'button';
    forth.dataset.ch = ch;
    forth.dataset.dir = 'forth';
    forth.textContent = 'Forth \\u25B6';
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
</script>
</body>
</html>
"""


def main():
    global cfg, API_TOKEN
    cfg = load_config()
    API_TOKEN = load_or_create_token()
    ok = init_hardware()

    with lock:
        for c in CHANNELS:
            release(c)
    threading.Thread(target=watchdog, daemon=True).start()

    print("Servo token:", API_TOKEN)
    if not os.environ.get("SERVO_TOKEN"):
        print("Token file:", TOKEN_FILE)
    print("Joints:", ", ".join(f"{ch}:{JOINTS[ch]}" for ch in CHANNELS))
    if ok:
        print(f"PCA9685 connected at {hardware['address']}")
    else:
        print(f"WARNING: no PCA9685 at {hardware['address']} — UI running in demo mode")
        print("  ", hardware["error"])
    print("Open http://<pi-ip>:5000 and enter the token once.")

    try:
        app.run(host="0.0.0.0", port=5000, threaded=True, debug=False)
    finally:
        with lock:
            for c in CHANNELS:
                running[c] = None
                latched[c] = False
                cut_channel(c)
            if pca is not None:
                try:
                    pca.deinit()
                except Exception:
                    pass


if __name__ == "__main__":
    main()
