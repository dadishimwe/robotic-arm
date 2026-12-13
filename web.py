"""Flask routes for the arm control panel."""
import os
import secrets
import threading
import time

from flask import Flask, Response, jsonify, render_template, request, send_file, send_from_directory

import camera
import feedback
import hardware as hw
import sequences
import session_log
from config import (
    ACTIVE_CHANNELS,
    CHANNELS,
    MIN_US,
    MAX_US,
    SLEW_SCALES,
    SNAPS_DIR,
    channel_mode,
    clamp_drive_pulse,
    ensure_snaps_dir,
    save_config,
)

OPERATOR_TOKEN = None
VIEWER_TOKEN = None
app = Flask(__name__)
_aim_timers = []
_aim_lock = threading.Lock()


def set_api_token(token, viewer_token=None):
    global OPERATOR_TOKEN, VIEWER_TOKEN
    OPERATOR_TOKEN = token
    VIEWER_TOKEN = viewer_token or None


def _provided_token():
    return request.headers.get("X-Servo-Token") or request.args.get("token") or ""


def auth_role():
    provided = _provided_token()
    if OPERATOR_TOKEN and secrets.compare_digest(provided, OPERATOR_TOKEN):
        return "operator"
    if VIEWER_TOKEN and secrets.compare_digest(provided, VIEWER_TOKEN):
        return "viewer"
    return None


def require_token(min_role="viewer"):
    role = auth_role()
    if role is None:
        return jsonify(error="unauthorized"), 401
    if min_role == "operator" and role != "operator":
        return jsonify(error="operator token required", role=role), 403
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
        "role": auth_role() or "anonymous",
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
        "events": session_log.recent(50) if auth_role() == "operator" else [],
    }


def _deny_if_not_armed():
    if not hw.is_armed():
        return jsonify(error="not armed", armed=False, **public_state()), 403
    return None


@app.before_request
def check_api_auth():
    if request.path.startswith("/api/"):
        # Stream/snapshot use query token; still authenticated as viewer+.
        denied = require_token("viewer")
        if denied:
            return denied


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/sw.js")
def service_worker():
    return send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")


def _touch():
    if auth_role() == "operator":
        hw.touch_activity()


@app.post("/api/hello")
def api_hello():
    session_log.log("auth", role=auth_role() or "unknown")
    with hw.lock:
        _touch()
        hw.probe_still_connected()
        return jsonify(ok=True, **public_state())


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


@app.get("/api/events")
def api_events():
    denied = require_token("operator")
    if denied:
        return denied
    return jsonify(ok=True, events=session_log.recent(50))


@app.post("/api/arm")
def api_arm():
    denied = require_token("operator")
    if denied:
        return denied
    try:
        data = parse_json()
        want = bool(data.get("armed"))
        with hw.lock:
            hw.set_armed(want, stop_motion=not want)
            hw.touch_activity()
            session_log.log("armed" if want else "disarmed", role="operator")
            return jsonify(ok=True, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/hardware/retry")
def api_hardware_retry():
    denied = require_token("operator")
    if denied:
        return denied
    ok = hw.init_hardware()
    with hw.lock:
        if ok:
            for c in CHANNELS:
                if hw.running[c] is None:
                    hw.release(c)
        session_log.log("hardware_retry", ok=ok)
        return jsonify(ok=ok, **public_state())


@app.post("/api/config")
def api_set_config():
    denied = require_token("operator")
    if denied:
        return denied
    try:
        data = parse_json()
        with hw.lock:
            hw.touch_activity()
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

            pos_keys = (
                "min_us", "max_us", "center_us", "angle_step", "mode",
                "soft_min", "soft_max",
            )
            if "ch" in data and any(k in data for k in pos_keys):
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
                for key in ("soft_min", "soft_max"):
                    if key in data:
                        ch_cfg[key] = max(0, min(180, int(data[key])))
                if "angle_step" in data:
                    ch_cfg["angle_step"] = max(1, min(45, int(data["angle_step"])))
                if ch_cfg.get("min_us", 0) > ch_cfg.get("max_us", 0):
                    ch_cfg["min_us"], ch_cfg["max_us"] = ch_cfg["max_us"], ch_cfg["min_us"]
                if channel_mode(ch_cfg) == "positional":
                    hw.set_angle(ch, ch_cfg.get("angle", 90), persist=False)

            save_config(hw.cfg)
            session_log.log("config", keys=",".join(sorted(data.keys()))[:120])
        return jsonify(ok=True, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/run")
def api_run():
    denied = require_token("operator")
    if denied:
        return denied
    try:
        data = parse_json()
        ch, direction = int(data["ch"]), data["dir"]
        if ch not in CHANNELS or direction not in ("back", "forth"):
            raise ValueError("bad request")
        use_latch = bool(data.get("latch"))
        with hw.lock:
            gate = _deny_if_not_armed()
            if gate:
                return gate
            if channel_mode(hw.cfg["channels"][str(ch)]) == "positional":
                raise ValueError("channel is positional — use /api/position")
            if (feedback.status_payload()["limits"]["triggered"] or {}).get(str(ch)):
                hw.release(ch)
                return jsonify(error="limit switch active", **public_state()), 409
            hw.touch_activity()
            hw.run_channel(ch, direction, use_latch)
            session_log.log("run", ch=ch, dir=direction, latch=use_latch)
        return jsonify(ok=True, **public_state())
    except PermissionError as e:
        return jsonify(error=str(e), armed=False, **public_state()), 403
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/position")
def api_position():
    denied = require_token("operator")
    if denied:
        return denied
    try:
        data = parse_json()
        ch = int(data["ch"])
        if ch not in CHANNELS:
            raise ValueError("bad channel")
        with hw.lock:
            gate = _deny_if_not_armed()
            if gate:
                return gate
            if channel_mode(hw.cfg["channels"][str(ch)]) != "positional":
                raise ValueError("channel is not positional")
            hw.touch_activity()
            if "delta" in data:
                angle, us = hw.nudge_angle(ch, int(data["delta"]), persist=True)
            elif "angle" in data:
                angle, us = hw.set_angle(ch, int(data["angle"]), persist=True)
            else:
                raise ValueError("expected angle or delta")
            session_log.log("position", ch=ch, angle=angle, us=us)
        return jsonify(ok=True, angle=angle, us=us, **public_state())
    except PermissionError as e:
        return jsonify(error=str(e), armed=False, **public_state()), 403
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/aim")
def api_aim():
    """Click-to-aim: normalized dx/dy (-1..1) → base burst + shoulder nudge."""
    denied = require_token("operator")
    if denied:
        return denied
    try:
        data = parse_json()
        dx = float(data.get("dx", 0))
        dy = float(data.get("dy", 0))
        dx = max(-1.0, min(1.0, dx))
        dy = max(-1.0, min(1.0, dy))
        with hw.lock:
            gate = _deny_if_not_armed()
            if gate:
                return gate
            ui = hw.cfg.setdefault("ui", {})
            if not ui.get("targeting", True):
                return jsonify(error="targeting off", **public_state()), 409
            dead = float(ui.get("aim_deadzone", 0.05))
            base_ms = int(ui.get("aim_base_ms", 160))
            shoulder_gain = int(ui.get("aim_shoulder_deg", 12))
            moved = {"base": None, "shoulder_delta": 0}

            hw.touch_activity()
            if abs(dx) >= dead:
                direction = "forth" if dx > 0 else "back"
                ms = max(40, min(400, int(round(base_ms * abs(dx)))))
                if channel_mode(hw.cfg["channels"]["0"]) == "continuous":
                    hw.run_channel(0, direction, False)

                    def _stop_base():
                        with hw.lock:
                            if hw.running[0] == direction and not hw.latched[0]:
                                hw.release(0)

                    t = threading.Timer(ms / 1000.0, _stop_base)
                    t.daemon = True
                    t.start()
                    with _aim_lock:
                        _aim_timers.append(t)
                    moved["base"] = direction
                    moved["base_ms"] = ms

            if abs(dy) >= dead:
                # Screen up (negative dy) raises shoulder by convention.
                delta = int(round(-dy * shoulder_gain))
                if delta:
                    hw.nudge_angle(1, delta, persist=True)
                    moved["shoulder_delta"] = delta

            session_log.log(
                "aim",
                dx=round(dx, 3),
                dy=round(dy, 3),
                base=moved.get("base"),
                shoulder_delta=moved.get("shoulder_delta", 0),
            )
        return jsonify(ok=True, aim=moved, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/ui")
def api_ui():
    denied = require_token("operator")
    if denied:
        return denied
    try:
        data = parse_json()
        with hw.lock:
            ui = hw.cfg.setdefault("ui", {})
            if "targeting" in data:
                ui["targeting"] = bool(data["targeting"])
            if "slew" in data:
                slew = str(data["slew"]).lower()
                if slew in SLEW_SCALES:
                    ui["slew"] = slew
            if "cam_quality" in data:
                cq = str(data["cam_quality"]).lower()
                if cq in ("lq", "hq", "uhd"):
                    applied, q_ok, q_err = camera.set_quality(cq)
                    ui["cam_quality"] = applied
                    save_config(hw.cfg)
                    out = {"ok": q_ok, **public_state()}
                    if q_err:
                        out["warning"] = q_err
                    if not q_ok:
                        out["error"] = q_err or "Resolution change failed"
                        return jsonify(out), 409
                    return jsonify(out)
            for key, lo, hi in (
                ("aim_base_ms", 40, 400),
                ("aim_shoulder_deg", 1, 30),
                ("idle_disarm_min", 1, 240),
            ):
                if key in data:
                    ui[key] = max(lo, min(hi, int(data[key])))
            if "aim_deadzone" in data:
                ui["aim_deadzone"] = max(0.0, min(0.4, float(data["aim_deadzone"])))
            hw.touch_activity()
            save_config(hw.cfg)
        return jsonify(ok=True, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


@app.post("/api/stop")
def api_stop():
    # E-STOP / stop: operator only (trusted Twingate / LAN).
    denied = require_token("operator")
    if denied:
        return denied
    try:
        data = parse_json()
        with hw.lock:
            hw.touch_activity()
            if data.get("all") or data.get("estop"):
                sequences.stop()
                hw.stop_all(force_cut=True)
                if data.get("estop"):
                    hw.set_armed(False, stop_motion=False)
                    session_log.log("estop")
            else:
                ch = int(data["ch"])
                if ch not in CHANNELS:
                    raise ValueError("bad channel")
                hw.release(ch)
        return jsonify(ok=True, **public_state())
    except (ValueError, KeyError, TypeError) as e:
        return jsonify(error=str(e)), 400


def _apply_preset_channel(ch, src):
    key = str(ch)
    dst = hw.cfg["channels"][key]
    for pulse_key in ("back", "stop", "forth"):
        if pulse_key in src:
            dst[pulse_key] = int(src[pulse_key])
    for pulse_key in ("back", "forth"):
        dst[pulse_key] = clamp_drive_pulse(hw.cfg, ch, pulse_key, dst[pulse_key])
    if channel_mode(src) == "positional" or channel_mode(dst) == "positional":
        dst["mode"] = "positional"
        for k in ("min_us", "max_us", "center_us", "angle_step", "soft_min", "soft_max"):
            if k in src and src[k] is not None:
                dst[k] = int(src[k])
        angle = int(src.get("angle", dst.get("angle", 90)))
        hw.set_angle(ch, angle, persist=False)
    elif hw.running[ch] is None:
        hw.release(ch)


@app.post("/api/presets/<name>/save")
def api_preset_save(name):
    denied = require_token("operator")
    if denied:
        return denied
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
        session_log.log("preset_save", name=name)
    return jsonify(ok=True, **public_state())


@app.post("/api/presets/<name>/apply")
def api_preset_apply(name):
    denied = require_token("operator")
    if denied:
        return denied
    with hw.lock:
        gate = _deny_if_not_armed()
        if gate:
            return gate
        hw.touch_activity()
        preset = (hw.cfg.get("presets") or {}).get(name)
        if not preset:
            return jsonify(error="unknown preset"), 404
        for ch in CHANNELS:
            key = str(ch)
            src = preset["channels"].get(key) or hw.cfg["channels"][key]
            _apply_preset_channel(ch, src)
        save_config(hw.cfg)
        # PARK/fold disarms after applying safe pose.
        if str(name).lower() in ("fold", "park"):
            hw.set_armed(False, stop_motion=False)
            for ch in CHANNELS:
                if channel_mode(hw.cfg["channels"][str(ch)]) != "positional":
                    hw.release(ch)
        session_log.log("preset_apply", name=name, armed=hw.is_armed())
    return jsonify(ok=True, **public_state())


@app.post("/api/sequences/<name>/run")
def api_sequence_run(name):
    denied = require_token("operator")
    if denied:
        return denied
    with hw.lock:
        gate = _deny_if_not_armed()
        if gate:
            return gate
    try:
        status = sequences.start(hw, name)
        session_log.log("sequence", name=name)
        return jsonify(ok=True, sequence=status, **public_state())
    except ValueError as e:
        return jsonify(error=str(e)), 400


@app.post("/api/sequences/stop")
def api_sequence_stop():
    denied = require_token("operator")
    if denied:
        return denied
    sequences.stop()
    with hw.lock:
        hw.stop_all()
    return jsonify(ok=True, **public_state())


@app.post("/api/selftest")
def api_selftest():
    denied = require_token("operator")
    if denied:
        return denied
    with hw.lock:
        gate = _deny_if_not_armed()
        if gate:
            return gate
    sequences.stop()
    ok, error, results = hw.self_test()
    session_log.log("selftest", ok=ok)
    return jsonify(ok=ok, error=error, results=results, **public_state()), (200 if ok else 409)


@app.get("/api/camera/status")
def api_camera_status():
    return jsonify(ok=True, **public_state())


@app.post("/api/camera/start")
def api_camera_start():
    denied = require_token("operator")
    if denied:
        return denied
    ui = (hw.cfg.get("ui") or {})
    applied, q_ok, q_err = camera.set_quality(ui.get("cam_quality") or "lq")
    if applied and applied != (ui.get("cam_quality") or "lq"):
        ui["cam_quality"] = applied
        save_config(hw.cfg)
    ok, error = camera.start()
    if not ok:
        return jsonify(ok=False, error=error or q_err or "Camera start failed", **public_state()), 409
    session_log.log("camera_start", backend=(camera.status() or {}).get("backend"), quality=applied)
    body = {"ok": True, **public_state()}
    if not q_ok and q_err:
        body["warning"] = q_err
    return jsonify(body)


@app.post("/api/camera/stop")
def api_camera_stop():
    denied = require_token("operator")
    if denied:
        return denied
    camera.stop()
    session_log.log("camera_stop")
    return jsonify(ok=True, **public_state())


@app.get("/api/camera/stream")
def api_camera_stream():
    # Do not wake the sensor from a lingering <img> request after CAM OFF.
    st = camera.status()
    if not st.get("available"):
        return jsonify(error=st.get("error") or "Camera unavailable"), 503
    if not st.get("wanted"):
        return jsonify(error="Camera is off — press CAM ON"), 409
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
    denied = require_token("operator")
    if denied:
        return denied
    mark = request.args.get("mark", "1") != "0"
    data, error, path = camera.snapshot_jpeg(mark_aim=mark, save=True)
    if not data:
        # Auto E-STOP if optic fails while armed and moving.
        with hw.lock:
            if hw.is_armed() and (hw.motion_snapshot().get("any_running") or hw.motion_snapshot().get("any_latched")):
                hw.auto_estop("camera_snap_fail")
                session_log.log("auto_estop", reason="camera_snap_fail")
        return jsonify(error=error or "Snapshot failed"), 503
    session_log.log("snap", path=os.path.basename(path) if path else None)
    return Response(
        data,
        mimetype="image/jpeg",
        headers={
            "Content-Disposition": "inline; filename=arm-snapshot.jpg",
            "Cache-Control": "no-store",
            "X-Snap-File": os.path.basename(path) if path else "",
        },
    )


@app.get("/api/camera/gallery")
def api_camera_gallery():
    return jsonify(ok=True, items=camera.list_gallery(40))


@app.get("/api/camera/gallery/<name>")
def api_camera_gallery_file(name):
    path = camera.gallery_path(name)
    if not path:
        return jsonify(error="not found"), 404
    return send_file(path, mimetype="image/jpeg")


@app.delete("/api/camera/gallery/<name>")
def api_camera_gallery_delete(name):
    denied = require_token("operator")
    if denied:
        return denied
    ok, error = camera.delete_gallery(name)
    if not ok:
        return jsonify(error=error or "delete failed"), 404
    session_log.log("snap_delete", name=name)
    return jsonify(ok=True, items=camera.list_gallery(40))
