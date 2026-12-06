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

CHANNELS = [0, 1, 2]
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
        return jsonify(channels=CHANNELS, config=cfg, min_us=MIN_US, max_us=MAX_US)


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
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Servo Control</title>
<style>
  :root { color-scheme: light dark; font-family: system-ui, sans-serif; }
  body { margin: 0; padding: 16px; max-width: 760px; margin-inline: auto; }
  h1 { font-size: 1.3rem; margin: 0 0 12px; }
  .top { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin-bottom: 16px; }
  .card { border: 1px solid #8884; border-radius: 12px; padding: 14px; margin-bottom: 14px; }
  .card h2 { font-size: 1.05rem; margin: 0 0 10px; }
  .btns { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px; }
  button { font-size: 1.1rem; padding: 18px 8px; border-radius: 10px; border: 1px solid #8886;
           background: #8882; cursor: pointer; touch-action: none; user-select: none;
           -webkit-user-select: none; -webkit-touch-callout: none; }
  button.on { background: #1D9E75; color: white; }
  button.stopall { background: #E24B4A; color: white; font-weight: 600; padding: 12px 18px; touch-action: auto; }
  .fields { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
  label { font-size: 0.8rem; display: flex; flex-direction: column; gap: 4px; }
  input[type=number], input[type=password] {
    font-size: 1rem; padding: 8px; border-radius: 8px; border: 1px solid #8886;
    width: 100%; box-sizing: border-box;
  }
  #status { font-size: 0.85rem; min-height: 1.2em; opacity: 0.8; }
  .note { font-size: 0.8rem; opacity: 0.75; }
  #gate { display: none; }
  #gate.open { display: block; }
  #app { display: none; }
  #app.open { display: block; }
  .gate-row { display: flex; gap: 10px; align-items: end; flex-wrap: wrap; }
  .gate-row label { flex: 1; min-width: 180px; }
  .gate-row button { padding: 10px 16px; touch-action: auto; }
</style>
</head>
<body>
<div id="gate" class="open">
  <h1>Servo Control</h1>
  <p class="note">Enter the access token (printed when the server starts, or from servo_token.txt).</p>
  <div class="gate-row">
    <label>Token
      <input type="password" id="token" autocomplete="current-password">
    </label>
    <button id="unlock" type="button">Unlock</button>
  </div>
</div>

<div id="app">
<h1>Servo Control</h1>
<div class="top">
  <button class="stopall" id="stopall">STOP ALL</button>
  <label style="flex-direction:row;align-items:center;gap:8px">
    <input type="checkbox" id="cut"> Cut signal when stopped
  </label>
</div>
<div id="cards"></div>
<p class="note">Hold a button to move. Release to stop. Pulses are in microseconds
(about 1500 to 1800 is slow; further from the stop value is faster). If a direction is
reversed, swap the Back and Forth numbers.</p>
</div>
<div id="status"></div>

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
  wrap.textContent = label;
  const input = document.createElement('input');
  input.type = 'number'; input.value = value; input.min = min; input.max = max; input.step = 5;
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
  info.channels.forEach(ch => {
    const c = info.config.channels[String(ch)];
    const card = document.createElement('div');
    card.className = 'card';
    card.innerHTML = '<h2>Channel ' + ch + '</h2>';
    const btns = document.createElement('div');
    btns.className = 'btns';
    const back = document.createElement('button'); back.textContent = '\\u25C0 Back';
    const forth = document.createElement('button'); forth.textContent = 'Forth \\u25B6';
    btns.append(back, forth);
    bindHold(back, ch, 'back');
    bindHold(forth, ch, 'forth');
    const fields = document.createElement('div');
    fields.className = 'fields';
    fields.append(
      makeField('Back pulse', ch, 'back', c.back, info.min_us, info.max_us),
      makeField('Stop pulse', ch, 'stop', c.stop, info.min_us, info.max_us),
      makeField('Forth pulse', ch, 'forth', c.forth, info.min_us, info.max_us)
    );
    card.append(btns, fields);
    cards.appendChild(card);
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
