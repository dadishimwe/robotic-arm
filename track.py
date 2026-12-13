"""Motion center-lock: follow largest moving blob with anti-spin base limits."""
from __future__ import annotations

import threading
import time

import aimctl
import camera
import hardware as hw
import session_log
from config import save_config

_lock = threading.Lock()
_thread = None
_stop = threading.Event()
_opencv_ok = None
_opencv_error = None
_prev_gray = None
_lost = 0
_last_base_at = 0.0
_same_dir = None
_same_dir_count = 0
_active = False
_last_error = None
_min_area = 400
_interval_s = 0.125


def opencv_available():
    global _opencv_ok, _opencv_error
    if _opencv_ok is not None:
        return _opencv_ok
    try:
        import cv2  # noqa: F401

        _opencv_ok = True
        _opencv_error = None
    except Exception as exc:
        _opencv_ok = False
        _opencv_error = f"OpenCV unavailable: {exc}"
    return _opencv_ok


def status_payload():
    ui = (hw.cfg or {}).get("ui") or {}
    with _lock:
        return {
            "enabled": bool(ui.get("track_motion")),
            "active": bool(_active),
            "opencv": bool(opencv_available()),
            "error": _opencv_error or _last_error,
            "lost_frames": _lost,
        }


def _reset_motion_state():
    global _prev_gray, _lost, _same_dir, _same_dir_count, _active, _last_base_at
    _prev_gray = None
    _lost = 0
    _same_dir = None
    _same_dir_count = 0
    _active = False
    _last_base_at = 0.0


def disable(persist=True, reason="track_off"):
    """Kill switch: stop hunting, halt base, optionally clear ui.track_motion."""
    global _last_error
    with _lock:
        _reset_motion_state()
    aimctl.halt_base()
    if hw.cfg is not None:
        with hw.lock:
            ui = hw.cfg.setdefault("ui", {})
            if ui.get("track_motion"):
                ui["track_motion"] = False
                if persist:
                    save_config(hw.cfg)
                session_log.log("track_disable", reason=reason)
    _last_error = None


def enable():
    """Turn TRACK on (config). Returns (ok, error)."""
    global _last_error
    if not opencv_available():
        _last_error = _opencv_error or "OpenCV required for TRACK"
        return False, _last_error
    with hw.lock:
        ui = hw.cfg.setdefault("ui", {})
        ui["track_motion"] = True
        save_config(hw.cfg)
    with _lock:
        _reset_motion_state()
    session_log.log("track_enable")
    _last_error = None
    return True, None


def _ui_int(ui, key, default):
    try:
        return int(ui.get(key, default))
    except (TypeError, ValueError):
        return default


def _ui_float(ui, key, default):
    try:
        return float(ui.get(key, default))
    except (TypeError, ValueError):
        return default


def _largest_motion_centroid(rgb):
    """Return (dx, dy) normalized to [-1,1] or None if no blob."""
    global _prev_gray
    import cv2
    import numpy as np

    gray = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (21, 21), 0)
    if _prev_gray is None or _prev_gray.shape != gray.shape:
        _prev_gray = gray
        return None
    delta = cv2.absdiff(_prev_gray, gray)
    _prev_gray = gray
    _, thresh = cv2.threshold(delta, 25, 255, cv2.THRESH_BINARY)
    thresh = cv2.dilate(thresh, None, iterations=2)
    contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    best_area = 0
    for c in contours:
        area = cv2.contourArea(c)
        if area < _min_area or area <= best_area:
            continue
        best_area = area
        best = c
    if best is None:
        return None
    m = cv2.moments(best)
    if not m or abs(m.get("m00", 0)) < 1e-6:
        return None
    cx = m["m10"] / m["m00"]
    cy = m["m01"] / m["m00"]
    h, w = gray.shape[:2]
    dx = (cx - (w * 0.5)) / max(1.0, w * 0.5)
    dy = (cy - (h * 0.5)) / max(1.0, h * 0.5)
    return max(-1.0, min(1.0, dx)), max(-1.0, min(1.0, dy))


def _tick():
    global _lost, _last_base_at, _same_dir, _same_dir_count, _active, _last_error

    ui = (hw.cfg or {}).get("ui") or {}
    if not ui.get("track_motion"):
        if _active:
            with _lock:
                _reset_motion_state()
            aimctl.halt_base()
        return

    if not hw.is_armed():
        # Disarm / idle-disarm clears hunting so refresh cannot resume.
        disable(persist=True, reason="disarmed")
        return

    st = camera.status()
    if not st.get("wanted") or not st.get("streaming"):
        disable(persist=True, reason="cam_off")
        return

    if not opencv_available():
        disable(persist=True, reason="no_opencv")
        return

    rgb = camera.capture_rgb_preview((320, 240))
    if rgb is None:
        _lost += 1
        if _lost >= _ui_int(ui, "track_lost_frames", 8):
            aimctl.halt_base()
            _active = False
        return

    with _lock:
        centroid = _largest_motion_centroid(rgb)

    dead = _ui_float(ui, "track_deadzone", 0.15)
    lost_lim = _ui_int(ui, "track_lost_frames", 8)
    cooldown = _ui_int(ui, "track_cooldown_ms", 450) / 1000.0
    same_lim = _ui_int(ui, "track_same_dir_limit", 3)
    base_ms = _ui_int(ui, "track_base_ms", 100)
    shoulder = _ui_int(ui, "track_shoulder_deg", 6)

    if centroid is None:
        _lost += 1
        if _lost >= lost_lim:
            aimctl.halt_base()
            _same_dir = None
            _same_dir_count = 0
            _active = False
        return

    _lost = 0
    dx, dy = centroid
    _active = True

    now = time.monotonic()
    allow_base = abs(dx) >= dead
    allow_shoulder = abs(dy) >= dead

    if allow_base:
        direction = "forth" if dx > 0 else "back"
        if now - _last_base_at < cooldown:
            allow_base = False
        elif _same_dir == direction and _same_dir_count >= same_lim:
            # Anti-spin: freeze same-direction base until opposite error or loss.
            allow_base = False
        elif _same_dir is not None and direction != _same_dir:
            _same_dir = direction
            _same_dir_count = 0

    if not allow_base and not allow_shoulder:
        return

    moved = aimctl.apply_aim_burst(
        dx,
        dy,
        deadzone=dead,
        base_ms=base_ms,
        shoulder_gain=shoulder,
        base_ms_cap=150,
        require_targeting=False,
        log_event="track_aim",
        allow_base=allow_base,
        allow_shoulder=allow_shoulder,
    )
    if not moved:
        return

    if moved.get("base"):
        direction = moved["base"]
        _last_base_at = now
        if _same_dir == direction:
            _same_dir_count += 1
        else:
            _same_dir = direction
            _same_dir_count = 1


def _loop():
    while not _stop.wait(_interval_s):
        try:
            _tick()
        except Exception as exc:
            global _last_error
            _last_error = str(exc)[:120]


def start():
    global _thread
    opencv_available()
    _stop.clear()
    if _thread and _thread.is_alive():
        return
    _thread = threading.Thread(target=_loop, name="motion-track", daemon=True)
    _thread.start()


def shutdown():
    _stop.set()
    disable(persist=True, reason="shutdown")
    t = _thread
    if t and t.is_alive():
        t.join(timeout=1.0)
