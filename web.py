"""Flask routes for the arm control panel."""
import secrets
import time

from flask import Flask, jsonify, render_template, request

import hardware as hw
from config import CHANNELS, JOINTS, MIN_US, MAX_US, save_config

API_TOKEN = None

app = Flask(__name__)


def set_api_token(token):
    global API_TOKEN
    API_TOKEN = token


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
    return render_template("index.html")


@app.get("/api/config")
def api_get_config():
    with hw.lock:
        return jsonify(
            channels=CHANNELS,
            labels={str(ch): JOINTS[ch] for ch in CHANNELS},
            config=hw.cfg,
            min_us=MIN_US,
            max_us=MAX_US,
            hardware=hw.hardware_payload(),
            running={str(ch): hw.running[ch] for ch in CHANNELS},
            latched={str(ch): hw.latched[ch] for ch in CHANNELS},
        )


@app.post("/api/hardware/retry")
def api_hardware_retry():
    ok = hw.init_hardware()
    with hw.lock:
        if ok:
            for c in CHANNELS:
                if hw.running[c] is None:
                    hw.release(c)
        return jsonify(ok=ok, hardware=hw.hardware_payload())


@app.post("/api/config")
def api_set_config():
    try:
        data = parse_json()
        with hw.lock:
            if "cut_signal" in data:
                hw.cfg["cut_signal"] = bool(data["cut_signal"])
                for c in CHANNELS:
                    if hw.running[c] is None:
                        hw.release(c)
            if "ch" in data:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                for key in ("back", "stop", "forth"):
                    if key in data:
                        val = int(data[key])
                        if not MIN_US <= val <= MAX_US:
                            raise ValueError("pulse out of range")
                        hw.cfg["channels"][str(ch)][key] = val
                if hw.running[ch] is None:
                    hw.release(ch)
                elif hw.running[ch] in ("back", "forth"):
                    hw.set_us(ch, hw.cfg["channels"][str(ch)][hw.running[ch]])
            save_config(hw.cfg)
        return jsonify(ok=True, hardware=hw.hardware_payload())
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
        with hw.lock:
            hw.running[ch] = direction
            hw.latched[ch] = use_latch
            hw.last_beat[ch] = time.monotonic()
            hw.set_us(ch, hw.cfg["channels"][str(ch)][direction])
        return jsonify(
            ok=True,
            hardware=hw.hardware_payload(),
            demo_mode=not hw.hardware["connected"],
        )
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/stop")
def api_stop():
    try:
        data = parse_json()
        with hw.lock:
            if data.get("all"):
                for c in CHANNELS:
                    hw.release(c)
            else:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                hw.release(ch)
        return jsonify(ok=True, hardware=hw.hardware_payload())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400
