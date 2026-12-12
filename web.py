"""Flask routes for the arm control panel."""
import secrets

from flask import Flask, Response, jsonify, render_template, request, send_from_directory

import camera
import feedback
import hardware as hw
import sequences
from config import (
    ACTIVE_CHANNELS,
    CHANNELS,
    MIN_US,
    MAX_US,
    channel_mode,
    clamp_drive_pulse,
    save_config,
)

API_TOKEN = None
app = Flask(__name__)


def set_api_token(token):
    global API_TOKEN
    API_TOKEN = token


def require_token():
    provided = request.headers.get("X-Servo-Token") or request.args.get("token") or ""
    if not secrets.compare_digest(provided, API_TOKEN or ""):
        return jsonify(error="unauthorized"), 401
    return None



def parse_json():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("expected JSON object")
    return data


def public_state():
    motion = hw.motion_snapshot()
    return {
        "hardware": hw.hardware_payload(),
        "camera": camera.status(),
        "sequence": sequences.status_payload(),
        "feedback": feedback.status_payload(),
        **motion,
        "config": {
            "cut_signal": hw.cfg["cut_signal"],
            "max_offset_us": hw.cfg["max_offset_us"],
            "labels": hw.cfg["labels"],
            "reversed": hw.cfg["reversed"],
            "channels": hw.cfg["channels"],
            "presets": {
                name: {"label": p["label"]} for name, p in hw.cfg.get("presets", {}).items()
            },
            "sequences": {
                name: {"label": s["label"]} for name, s in hw.cfg.get("sequences", {}).items()
            },
            "limits": hw.cfg.get("limits"),
            "encoders": hw.cfg.get("encoders"),
            "ui": hw.cfg.get("ui") or {"active_channels": list(ACTIVE_CHANNELS), "targeting": True},
        },
        "channels": CHANNELS,
        "active_channels": (hw.cfg.get("ui") or {}).get("active_channels") or list(ACTIVE_CHANNELS),
        "min_us": MIN_US,
        "max_us": MAX_US,
    }


@app.before_request
def check_api_auth():
    if request.path.startswith("/api/"):
        denied = require_token()
        if denied:
            return denied


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/sw.js")
def service_worker():
    # Served from site root so the PWA worker can control the whole origin.
    return send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")


@app.get("/api/config")
def api_get_config():
    with hw.lock:
        hw.probe_still_connected()
        return jsonify(public_state())


@app.get("/api/status")
def api_status():
    with hw.lock:
        hw.probe_still_connected()
        return jsonify(public_state())


@app.post("/api/hardware/retry")
def api_hardware_retry():
    ok = hw.init_hardware()
    with hw.lock:
        if ok:
            for c in CHANNELS:
                if hw.running[c] is None:
                    hw.release(c)
        return jsonify(ok=ok, **public_state())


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

            if "max_offset_us" in data:
                hw.cfg["max_offset_us"] = max(20, min(1000, int(data["max_offset_us"])))

            if "label" in data and "ch" in data:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                label = str(data["label"]).strip() or hw.cfg["labels"][str(ch)]
                hw.cfg["labels"][str(ch)] = label[:32]

            if "reversed" in data and "ch" in data:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                hw.cfg["reversed"][str(ch)] = bool(data["reversed"])
                if hw.running[ch] in ("back", "forth"):
                    hw.drive_direction(ch, hw.running[ch])

            if "limits" in data and isinstance(data["limits"], dict):
                lim = data["limits"]
                if "enabled" in lim:
                    hw.cfg["limits"]["enabled"] = bool(lim["enabled"])
                if "active_high" in lim:
                    hw.cfg["limits"]["active_high"] = bool(lim["active_high"])
                if "pins" in lim and isinstance(lim["pins"], dict):
                    for ch in CHANNELS:
                        key = str(ch)
                        if key in lim["pins"]:
                            pin = lim["pins"][key]
                            hw.cfg["limits"]["pins"][key] = (
                                None if pin in (None, "", False) else int(pin)
                            )
                feedback.reconfigure()

            if "ch" in data and any(k in data for k in ("back", "stop", "forth")):
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                for key in ("back", "stop", "forth"):
                    if key in data:
                        val = int(data[key])
                        if not MIN_US <= val <= MAX_US:
                            raise ValueError("pulse out of range")
                        hw.cfg["channels"][str(ch)][key] = val
                for key in ("back", "forth"):
                    hw.cfg["channels"][str(ch)][key] = clamp_drive_pulse(
                        hw.cfg, ch, key, hw.cfg["channels"][str(ch)][key]
                    )
                if hw.running[ch] is None:
                    hw.release(ch)
                elif hw.running[ch] in ("back", "forth"):
                    hw.drive_direction(ch, hw.running[ch])

            if "ch" in data and any(k in data for k in ("min_us", "max_us", "center_us", "angle_step", "mode")):
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                ch_cfg = hw.cfg["channels"][str(ch)]
                if "mode" in data:
                    mode = str(data["mode"]).lower()
                    ch_cfg["mode"] = "positional" if mode == "positional" else "continuous"
                for key in ("min_us", "max_us", "center_us"):
                    if key in data:
                        val = int(data[key])
                        if not MIN_US <= val <= MAX_US:
                            raise ValueError("pulse out of range")
                        ch_cfg[key] = val
                if "angle_step" in data:
                    ch_cfg["angle_step"] = max(1, min(45, int(data["angle_step"])))
                if ch_cfg.get("min_us", 0) > ch_cfg.get("max_us", 0):
                    ch_cfg["min_us"], ch_cfg["max_us"] = ch_cfg["max_us"], ch_cfg["min_us"]
                if channel_mode(ch_cfg) == "positional":
                    # Re-apply current angle with new limits.
                    hw.set_angle(ch, ch_cfg.get("angle", 90), persist=False)

            save_config(hw.cfg)
        return jsonify(ok=True, **public_state())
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
            if channel_mode(hw.cfg["channels"][str(ch)]) == "positional":
                raise ValueError("channel is positional — use /api/position")
            if (feedback.status_payload()["limits"]["triggered"] or {}).get(str(ch)):
                hw.release(ch)
                return jsonify(error="limit switch active", **public_state()), 409
            hw.run_channel(ch, direction, use_latch)
        return jsonify(ok=True, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/position")
def api_position():
    """Set or nudge a positional joint: { ch, angle } or { ch, delta }."""
    try:
        data = parse_json()
        ch = int(data["ch"])
        if ch not in CHANNELS:
            raise ValueError("bad channel")
        with hw.lock:
            if channel_mode(hw.cfg["channels"][str(ch)]) != "positional":
                raise ValueError("channel is not positional")
            if "delta" in data:
                angle, us = hw.nudge_angle(ch, int(data["delta"]), persist=True)
            elif "angle" in data:
                angle, us = hw.set_angle(ch, int(data["angle"]), persist=True)
            else:
                raise ValueError("expected angle or delta")
        return jsonify(ok=True, angle=angle, us=us, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/ui")
def api_ui():
    """Persist UI prefs (targeting overlay, etc.)."""
    try:
        data = parse_json()
        with hw.lock:
            ui = hw.cfg.setdefault("ui", {})
            if "targeting" in data:
                ui["targeting"] = bool(data["targeting"])
            save_config(hw.cfg)
        return jsonify(ok=True, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/stop")
def api_stop():
    try:
        data = parse_json()
        with hw.lock:
            if data.get("all") or data.get("estop"):
                sequences.stop()
                # E-STOP always cuts PWM so a bad Stop pulse cannot keep spinning.
                hw.stop_all(force_cut=True)
            else:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                hw.release(ch)
        return jsonify(ok=True, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/presets/<name>/save")
def api_preset_save(name):
    name = str(name)[:40]
    try:
        data = parse_json()
    except ValueError:
        data = {}
    with hw.lock:
        label = str(data.get("label") or name)[:40]
        hw.cfg.setdefault("presets", {})[name] = {
            "label": label,
            "channels": {k: dict(v) for k, v in hw.cfg["channels"].items()},
        }
        save_config(hw.cfg)
    return jsonify(ok=True, **public_state())


@app.post("/api/presets/<name>/apply")
def api_preset_apply(name):
    with hw.lock:
        preset = (hw.cfg.get("presets") or {}).get(name)
        if not preset:
            return jsonify(error="unknown preset"), 404
        for ch in CHANNELS:
            key = str(ch)
            src = preset["channels"].get(key) or hw.cfg["channels"][key]
            for pulse_key in ("back", "stop", "forth"):
                hw.cfg["channels"][key][pulse_key] = int(src[pulse_key])
            for pulse_key in ("back", "forth"):
                hw.cfg["channels"][key][pulse_key] = clamp_drive_pulse(
                    hw.cfg, ch, pulse_key, hw.cfg["channels"][key][pulse_key]
                )
            if hw.running[ch] is None:
                hw.release(ch)
        save_config(hw.cfg)
    return jsonify(ok=True, **public_state())


@app.post("/api/sequences/<name>/run")
def api_sequence_run(name):
    try:
        status = sequences.start(hw, name)
        return jsonify(ok=True, sequence=status, **public_state())
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/sequences/stop")
def api_sequence_stop():
    sequences.stop()
    with hw.lock:
        hw.stop_all()
    return jsonify(ok=True, **public_state())


@app.post("/api/selftest")
def api_selftest():
    sequences.stop()
    ok, error, results = hw.self_test()
    return jsonify(ok=ok, error=error, results=results, **public_state()), (200 if ok else 409)


@app.get("/api/camera/status")
def api_camera_status():
    return jsonify(ok=True, camera=camera.status(), **public_state())


@app.post("/api/camera/start")
def api_camera_start():
    ok, error = camera.start()
    body = {"ok": ok, "camera": camera.status(), **public_state()}
    if not ok:
        body["error"] = error or "Camera start failed"
        return jsonify(body), 409
    return jsonify(body)


@app.post("/api/camera/stop")
def api_camera_stop():
    camera.stop()
    return jsonify(ok=True, camera=camera.status(), **public_state())


@app.get("/api/camera/stream")
def api_camera_stream():
    """Live MJPEG. Auth via ?token= (browser <img> cannot send headers)."""
    st = camera.status()
    if not st.get("available"):
        return jsonify(error=st.get("error") or "Camera unavailable"), 503
    ok, error = camera.start()
    if not ok:
        return jsonify(error=error or "Camera start failed"), 503
    return Response(
        camera.mjpeg_generator(),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/camera/snapshot")
def api_camera_snapshot():
    data, error = camera.snapshot_jpeg()
    if not data:
        return jsonify(error=error or "Snapshot failed"), 503
    return Response(
        data,
        mimetype="image/jpeg",
        headers={
            "Content-Disposition": "inline; filename=arm-snapshot.jpg",
            "Cache-Control": "no-store",
        },
    )
