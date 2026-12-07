"""
Web control panel for continuous-rotation servos on a PCA9685.

Install:   sudo apt install -y python3-flask      (or: pip3 install flask --break-system-packages)
Run:       python3 servo.py
Open:      http://<pi-ip-address>:5000   (find the address with: hostname -I)

Hold a button to move a servo; let go and it stops. If the browser disconnects
or the phone locks, the server stops the servo by itself after 0.6 s.
Settings are saved to servo_config.json next to this file.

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

cfg = None
lock = threading.Lock()
running = {ch: None for ch in CHANNELS}
last_beat = {ch: 0.0 for ch in CHANNELS}
pca = None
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


def init_hardware():
    global pca
    import board
    import busio
    from adafruit_pca9685 import PCA9685

    i2c = busio.I2C(board.SCL, board.SDA)
    pca = PCA9685(i2c)
    pca.frequency = 50


def set_us(ch, us):
    us = max(MIN_US, min(MAX_US, int(us)))
    pca.channels[ch].duty_cycle = int((us / 20000) * 65535)


def release(ch):
    """Stop the servo. Call with the lock held."""
    running[ch] = None
    if cfg["cut_signal"]:
        pca.channels[ch].duty_cycle = 0
    else:
        set_us(ch, cfg["channels"][str(ch)]["stop"])


def watchdog():
    while True:
        time.sleep(0.1)
        now = time.monotonic()
        with lock:
            for ch in CHANNELS:
                if running[ch] and now - last_beat[ch] > HEARTBEAT_TIMEOUT:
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
        )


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
            save_config()
        return jsonify(ok=True)
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/run")
def api_run():
    try:
        data = parse_json()
        ch, direction = int(data["ch"]), data["dir"]
        if ch not in CHANNELS or direction not in ("back", "forth"):
            raise ValueError("bad request")
        with lock:
            running[ch] = direction
            last_beat[ch] = time.monotonic()
            set_us(ch, cfg["channels"][str(ch)][direction])
        return jsonify(ok=True)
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
        return jsonify(ok=True)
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
  .note { font-size: 0.82rem; color: var(--muted); line-height: 1.4; }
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
  button.ghost {
    touch-action: auto;
    min-height: 40px;
    padding: 0 12px;
    font-size: 0.88rem;
    color: var(--muted);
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
    .grid { grid-template-columns: 1fr 1fr; }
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
  .fields {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    margin-top: 10px;
  }
  @media (max-width: 420px) {
    .fields { grid-template-columns: 1fr; }
    .toolbar { position: static; }
  }
  .footer-note { margin-top: 14px; }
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
    <div class="toolbar">
      <div class="toolbar-left">
        <h1>Arm Control</h1>
        <p class="sub">Hold to move · release to stop</p>
      </div>
      <div class="toolbar-right">
        <label class="check">
          <input type="checkbox" id="cut">
          Cut signal when stopped
        </label>
        <button class="stopall" id="stopall" type="button">STOP ALL</button>
      </div>
    </div>
    <div class="grid" id="cards"></div>
    <p class="note footer-note">Tune Stop pulse until the joint no longer creeps. Swap Back/Forth pulses if a direction feels reversed.</p>
  </div>
  <div id="status"></div>
</div>

<script>
const HOLD_INTERVAL = 200;
const TOKEN_KEY = 'servo_token';
const statusEl = document.getElementById('status');
const gateEl = document.getElementById('gate');
const appEl = document.getElementById('app');
let token = sessionStorage.getItem(TOKEN_KEY) || '';

function setStatus(msg) { statusEl.textContent = msg || ''; }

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
    if (!r.ok) throw new Error('request failed');
    setStatus('');
  }).catch(err => {
    if (err && err.message === 'unauthorized') {
      sessionStorage.removeItem(TOKEN_KEY);
      token = '';
      showGate('Wrong or missing token.');
      return;
    }
    setStatus('Connection problem: servos stop automatically.');
  });
}

function bindHold(btn, ch, dir) {
  let timer = null, active = false;
  const start = (e) => {
    e.preventDefault();
    if (active) return;
    active = true;
    try { btn.setPointerCapture(e.pointerId); } catch (_) {}
    btn.classList.add('on');
    post('/api/run', {ch, dir});
    timer = setInterval(() => post('/api/run', {ch, dir}), HOLD_INTERVAL);
  };
  const end = () => {
    if (!active) return;
    active = false;
    clearInterval(timer);
    btn.classList.remove('on');
    post('/api/stop', {ch});
  };
  btn.addEventListener('pointerdown', start);
  btn.addEventListener('pointerup', end);
  btn.addEventListener('pointercancel', end);
  btn.addEventListener('lostpointercapture', end);
  btn.addEventListener('contextmenu', e => e.preventDefault());
}

function makeField(label, ch, key, value, min, max) {
  const wrap = document.createElement('label');
  wrap.className = 'field';
  wrap.textContent = label;
  const input = document.createElement('input');
  input.type = 'number'; input.value = value; input.min = min; input.max = max; input.step = 5;
  input.inputMode = 'numeric';
  input.addEventListener('change', () => {
    const v = parseInt(input.value, 10);
    if (isNaN(v) || v < min || v > max) { input.value = value; return; }
    value = v;
    post('/api/config', {ch, [key]: v});
  });
  wrap.appendChild(input);
  return wrap;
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
    back.textContent = '\\u25C0 Back';
    const forth = document.createElement('button');
    forth.type = 'button';
    forth.textContent = 'Forth \\u25B6';
    btns.append(back, forth);
    bindHold(back, ch, 'back');
    bindHold(forth, ch, 'forth');

    const cal = document.createElement('details');
    cal.className = 'cal';
    const summary = document.createElement('summary');
    summary.textContent = 'Calibrate pulses';
    const fields = document.createElement('div');
    fields.className = 'fields';
    fields.append(
      makeField('Back', ch, 'back', c.back, info.min_us, info.max_us),
      makeField('Stop', ch, 'stop', c.stop, info.min_us, info.max_us),
      makeField('Forth', ch, 'forth', c.forth, info.min_us, info.max_us)
    );
    cal.append(summary, fields);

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
document.getElementById('stopall').addEventListener('click', () => post('/api/stop', {all: true}));
document.getElementById('cut').addEventListener('change', e => post('/api/config', {cut_signal: e.target.checked}));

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
    init_hardware()

    with lock:
        for c in CHANNELS:
            release(c)
    threading.Thread(target=watchdog, daemon=True).start()

    print("Servo token:", API_TOKEN)
    if not os.environ.get("SERVO_TOKEN"):
        print("Token file:", TOKEN_FILE)
    print("Joints:", ", ".join(f"{ch}:{JOINTS[ch]}" for ch in CHANNELS))
    print("Open http://<pi-ip>:5000 and enter the token once.")

    try:
        app.run(host="0.0.0.0", port=5000, threaded=True, debug=False)
    finally:
        with lock:
            for c in CHANNELS:
                pca.channels[c].duty_cycle = 0
        pca.deinit()


if __name__ == "__main__":
    main()
