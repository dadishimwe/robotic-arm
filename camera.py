"""CSI (picamera2) + USB V4L2 fallback for live MJPEG, snapshots, and gallery."""
from __future__ import annotations

import io
import os
import threading
import time
from datetime import datetime, timezone

from config import SNAPS_DIR, ensure_snaps_dir

# LQ = snappy aim; HQ / UHD = sharper optic (more CPU / latency).
_QUALITIES = {
    "lq": {"size": (640, 480), "fps": 15, "jpeg": 70},
    "hq": {"size": (1280, 720), "fps": 10, "jpeg": 78},
    "uhd": {"size": (1920, 1080), "fps": 6, "jpeg": 75},
}

_lock = threading.Lock()
_backend = None  # "csi" | "usb" | None
_picam = None
_cv_cap = None
_streaming = False
_wanted = False  # True only after CAM ON; CAM OFF keeps sensor closed
_last_error = None
_clients = 0
_quality = "lq"
_size = _QUALITIES["lq"]["size"]
_fps = _QUALITIES["lq"]["fps"]
_jpeg_quality = _QUALITIES["lq"]["jpeg"]
_sensor_name = None


def _apply_quality_locked(q: str) -> None:
    global _quality, _size, _fps, _jpeg_quality
    _quality = q
    cfg = _QUALITIES[q]
    _size = cfg["size"]
    _fps = cfg["fps"]
    _jpeg_quality = cfg["jpeg"]


def prefer_quality(name: str) -> str:
    """Remember preset without opening the camera (boot / idle)."""
    q = str(name or "lq").lower()
    if q not in _QUALITIES:
        q = "lq"
    with _lock:
        _apply_quality_locked(q)
    return q


def set_quality(name: str):
    """Set stream preset. Returns (applied_quality, ok, error_or_warning).

    Stops and reopens the camera when already streaming. On configure failure,
    falls back to the previous preset, then lq. If the camera was not open,
    only updates the preferred preset (start applies it later).
    """
    global _last_error
    q = str(name or "lq").lower()
    if q not in _QUALITIES:
        q = "lq"

    with _lock:
        prev = _quality
        was_live = _wanted and (_picam is not None or _cv_cap is not None)

    if not was_live:
        prefer_quality(q)
        return q, True, None

    if q == prev:
        return q, True, None

    # Keep user intent ON across the reopen (stop() alone would clear _wanted).
    stop()
    with _lock:
        _apply_quality_locked(q)

    ok, err = start()
    if ok:
        return q, True, None

    # Fallback: previous, then lq.
    err2 = None
    for fallback in (prev, "lq"):
        if fallback == q:
            continue
        with _lock:
            _apply_quality_locked(fallback)
        ok2, err2 = start()
        if ok2:
            warn = f"{q.upper()} failed → {fallback.upper()}" + (f" ({err})" if err else "")
            _last_error = warn
            # ok=True: optic is live on fallback; warning explains the downgrade.
            return fallback, True, warn

    _last_error = err or err2 or "Resolution change failed"
    return prev if prev in _QUALITIES else "lq", False, _last_error


def _detect_sensor():
    global _sensor_name
    if _sensor_name:
        return _sensor_name
    try:
        from picamera2 import Picamera2

        infos = Picamera2.global_camera_info() or []
        if infos:
            # Model often looks like 'ov5647' / '/base/.../ov5647@36'
            raw = str(infos[0].get("Model") or infos[0].get("Id") or "")
            low = raw.lower()
            if "ov5647" in low:
                _sensor_name = "ov5647"
            elif raw:
                _sensor_name = raw.split("/")[-1].split("@")[0] or raw
            else:
                _sensor_name = "csi"
            return _sensor_name
    except Exception:
        pass
    return None


def _probe_csi():
    try:
        from picamera2 import Picamera2

        infos = Picamera2.global_camera_info()
        if not infos:
            return False, "No CSI camera detected"
        _detect_sensor()
        return True, None
    except Exception as exc:
        return False, f"picamera2 not available: {exc}"


def _probe_usb():
    try:
        import cv2  # noqa: F401
    except Exception as exc:
        return False, f"OpenCV not available for USB cam: {exc}"
    # Presence of a device node is enough to offer fallback.
    for path in ("/dev/video0", "/dev/video1"):
        if os.path.exists(path):
            return True, None
    return False, "No USB V4L2 device (/dev/video0)"


def status():
    csi_ok, csi_err = _probe_csi()
    usb_ok, usb_err = _probe_usb()
    available = bool(csi_ok or usb_ok)
    with _lock:
        streaming = _streaming and (_picam is not None or _cv_cap is not None)
        wanted = _wanted
        backend = _backend
        last = _last_error
        size = list(_size)
        fps = _fps
        quality = _quality
    err = None
    if not available:
        err = csi_err or usb_err or last
    elif last and not streaming:
        err = last
    sensor = _detect_sensor() if csi_ok else None
    presets = {
        key: {"size": list(val["size"]), "fps": val["fps"]}
        for key, val in _QUALITIES.items()
    }
    return {
        "available": available,
        "streaming": bool(streaming),
        "wanted": bool(wanted),
        "backend": backend,
        "sensor": sensor,
        "csi_available": bool(csi_ok),
        "usb_available": bool(usb_ok),
        "error": err,
        "size": size,
        "fps": fps,
        "quality": quality,
        "presets": presets,
    }


def _encode_rgb_jpeg(array):
    try:
        from PIL import Image

        buf = io.BytesIO()
        Image.fromarray(array).convert("RGB").save(
            buf, format="JPEG", quality=_jpeg_quality, optimize=True
        )
        return buf.getvalue()
    except Exception:
        pass
    try:
        import simplejpeg

        return simplejpeg.encode_jpeg(array, quality=_jpeg_quality, colorspace="RGB")
    except Exception:
        pass
    raise RuntimeError("No JPEG encoder (install python3-pil)")


def _draw_crosshair_rgb(array):
    """Burn a simple cyan crosshair into an RGB ndarray (best-effort)."""
    try:
        import numpy as np

        img = np.asarray(array).copy()
        h, w = img.shape[:2]
        cx, cy = w // 2, h // 2
        color = (92, 225, 230)  # approx cyan in RGB
        thickness = max(1, w // 320)
        img[cy - thickness : cy + thickness + 1, max(0, cx - w // 8) : min(w, cx + w // 8)] = color
        img[max(0, cy - h // 8) : min(h, cy + h // 8), cx - thickness : cx + thickness + 1] = color
        r = max(12, min(w, h) // 8)
        # crude ring (diamond samples)
        for t in range(0, 360, 4):
            import math

            x = int(cx + r * math.cos(math.radians(t)))
            y = int(cy + r * math.sin(math.radians(t)))
            if 0 <= x < w and 0 <= y < h:
                img[y, x] = color
        return img
    except Exception:
        return array


def _start_csi_locked():
    global _picam, _backend, _last_error, _streaming, _size, _fps, _jpeg_quality
    from picamera2 import Picamera2

    cfgq = _QUALITIES[_quality]
    _size = cfgq["size"]
    _fps = cfgq["fps"]
    _jpeg_quality = cfgq["jpeg"]
    cam = Picamera2()
    config = cam.create_video_configuration(
        main={"size": _size, "format": "RGB888"},
        controls={"FrameRate": float(_fps)},
    )
    cam.configure(config)
    cam.start()
    time.sleep(0.2)
    _picam = cam
    _backend = "csi"
    _streaming = True
    _last_error = None
    return True


def _start_usb_locked():
    global _cv_cap, _backend, _last_error, _streaming, _size, _fps, _jpeg_quality
    import cv2

    cfgq = _QUALITIES[_quality]
    _size = cfgq["size"]
    _fps = cfgq["fps"]
    _jpeg_quality = cfgq["jpeg"]
    cap = None
    for idx in (0, 1):
        trial = cv2.VideoCapture(idx, cv2.CAP_V4L2)
        if trial is not None and trial.isOpened():
            cap = trial
            break
        if trial is not None:
            trial.release()
    if cap is None:
        _last_error = "Failed to open USB camera"
        return False
    w, h = _size
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
    cap.set(cv2.CAP_PROP_FPS, _fps)
    _cv_cap = cap
    _backend = "usb"
    _streaming = True
    _last_error = None
    return True


def _ensure_started_locked():
    global _last_error
    if _picam is not None or _cv_cap is not None:
        return True
    csi_ok, csi_err = _probe_csi()
    if csi_ok:
        try:
            return _start_csi_locked()
        except Exception as exc:
            _last_error = f"CSI open failed: {exc}"
    usb_ok, usb_err = _probe_usb()
    if usb_ok:
        try:
            if _start_usb_locked():
                return True
        except Exception as exc:
            _last_error = f"USB open failed: {exc}"
            return False
    if not csi_ok and not usb_ok:
        _last_error = csi_err or usb_err or "No camera"
    return False


def _release_hardware(cam, cap):
    """Fully stop/close so the CSI sensor can power down (reduces heat)."""
    if cam is not None:
        try:
            cam.stop()
        except Exception:
            pass
        try:
            cam.close()
        except Exception:
            pass
    if cap is not None:
        try:
            cap.release()
        except Exception:
            pass


def start():
    """Explicit CAM ON — opens the sensor and keeps it live until stop()."""
    global _wanted
    with _lock:
        _wanted = True
        if _ensure_started_locked():
            return True, None
        _wanted = False
        return False, _last_error or "Failed to start camera"


def stop():
    """Explicit CAM OFF — closes CSI/USB so the module is not left running hot."""
    global _picam, _cv_cap, _streaming, _clients, _backend, _wanted
    with _lock:
        _wanted = False
        _clients = 0
        cam = _picam
        cap = _cv_cap
        _picam = None
        _cv_cap = None
        _streaming = False
        _backend = None
    _release_hardware(cam, cap)
    return True, None


def _capture_rgb_locked():
    """Return an RGB ndarray from the live pipeline, or raise."""
    if _picam is not None:
        return _picam.capture_array("main")
    if _cv_cap is not None:
        import cv2

        ok, frame = _cv_cap.read()
        if not ok or frame is None:
            raise RuntimeError("USB frame grab failed")
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    raise RuntimeError("Camera not started")


def _capture_jpeg_locked(mark_aim=False):
    global _last_error
    array = _capture_rgb_locked()
    if mark_aim:
        array = _draw_crosshair_rgb(array)
    return _encode_rgb_jpeg(array)


def capture_rgb_preview(max_size=(320, 240)):
    """RGB preview for tracking. None if CAM OFF / not streaming."""
    global _last_error
    import numpy as np

    with _lock:
        if not _wanted or not _streaming or (_picam is None and _cv_cap is None):
            return None
        try:
            rgb = _capture_rgb_locked()
        except Exception as exc:
            _last_error = str(exc)
            return None
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return None
    h, w = arr.shape[:2]
    mw, mh = int(max_size[0]), int(max_size[1])
    if w > mw or h > mh:
        scale = min(mw / float(w), mh / float(h))
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        try:
            import cv2

            arr = cv2.resize(arr, (nw, nh), interpolation=cv2.INTER_AREA)
        except Exception:
            # Nearest-neighbor fallback without OpenCV.
            ys = (np.linspace(0, h - 1, nh)).astype(np.int32)
            xs = (np.linspace(0, w - 1, nw)).astype(np.int32)
            arr = arr[ys][:, xs]
    return arr


def snapshot_jpeg(mark_aim=True, save=True):
    """Return one JPEG; optionally burn aim mark and save into snaps/.

    If the optic is OFF, opens briefly for the snap then closes again so heat
    does not linger. If CAM ON, leaves the live pipeline running.
    """
    global _last_error, _picam, _cv_cap, _streaming, _backend
    transient = False
    with _lock:
        live = _wanted and (_picam is not None or _cv_cap is not None)
        if not live:
            transient = True
            if not _ensure_started_locked():
                return None, _last_error or "Failed to start camera", None
        try:
            data = _capture_jpeg_locked(mark_aim=mark_aim)
        except Exception as exc:
            _last_error = str(exc)
            data = None
            err = str(exc)
        else:
            err = None
        if transient:
            cam = _picam
            cap = _cv_cap
            _picam = None
            _cv_cap = None
            _streaming = False
            _backend = None
        else:
            cam = cap = None
    if transient:
        _release_hardware(cam, cap)
    if err or data is None:
        return None, err or "Capture failed", None
    path = None
    if save:
        try:
            ensure_snaps_dir()
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            path = os.path.join(SNAPS_DIR, f"{stamp}.jpg")
            with open(path, "wb") as f:
                f.write(data)
        except OSError as exc:
            path = None
            _last_error = f"Snap save failed: {exc}"
    return data, None, path


def list_gallery(limit=40):
    ensure_snaps_dir()
    try:
        names = [
            n for n in os.listdir(SNAPS_DIR)
            if n.lower().endswith((".jpg", ".jpeg"))
        ]
    except OSError:
        return []
    names.sort(reverse=True)
    out = []
    for name in names[: max(1, min(100, int(limit)))]:
        full = os.path.join(SNAPS_DIR, name)
        try:
            st = os.stat(full)
            out.append({"name": name, "bytes": st.st_size, "mtime": int(st.st_mtime)})
        except OSError:
            continue
    return out


def gallery_path(name: str):
    base = os.path.basename(str(name))
    if not base or base != name or ".." in base:
        return None
    if not base.lower().endswith((".jpg", ".jpeg")):
        return None
    full = os.path.join(SNAPS_DIR, base)
    if not os.path.isfile(full):
        return None
    return full


def delete_gallery(name: str):
    path = gallery_path(name)
    if not path:
        return False, "not found"
    try:
        os.unlink(path)
        return True, None
    except OSError as exc:
        return False, str(exc)


def mjpeg_generator():
    """Yield MJPEG only while CAM ON. Never re-opens after CAM OFF."""
    global _clients, _last_error
    with _lock:
        if not _wanted:
            return
        if not _ensure_started_locked():
            return
        _clients += 1
        interval = 1.0 / max(1, _fps)

    boundary = b"frame"
    try:
        while True:
            with _lock:
                if not _wanted or (_picam is None and _cv_cap is None) or not _streaming:
                    break
                try:
                    frame = _capture_jpeg_locked(mark_aim=False)
                except Exception as exc:
                    _last_error = str(exc)
                    break
            yield (
                b"--" + boundary + b"\r\n"
                b"Content-Type: image/jpeg\r\n"
                b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n"
                + frame + b"\r\n"
            )
            time.sleep(interval)
    finally:
        with _lock:
            _clients = max(0, _clients - 1)
