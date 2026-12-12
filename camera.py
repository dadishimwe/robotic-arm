"""Raspberry Pi CSI camera (picamera2 / libcamera) for live MJPEG + snapshots."""
from __future__ import annotations

import io
import threading
import time

WIDTH = 640
HEIGHT = 480
TARGET_FPS = 12
JPEG_QUALITY = 75

_lock = threading.Lock()
_picam = None
_streaming = False
_last_error = None
_clients = 0


def _probe_available():
    """Return (ok, error_message)."""
    try:
        from picamera2 import Picamera2  # noqa: F401
    except Exception as exc:
        return False, f"picamera2 not available: {exc}"
    try:
        from picamera2 import Picamera2

        infos = Picamera2.global_camera_info()
        if not infos:
            return False, "No CSI camera detected (check ribbon cable / camera_auto_detect)"
        return True, None
    except Exception as exc:
        return False, str(exc)


def status():
    available, err = _probe_available()
    with _lock:
        streaming = _streaming and _picam is not None
        last = _last_error
    return {
        "available": bool(available),
        "streaming": bool(streaming),
        "error": None if available else (err or last),
        "size": [WIDTH, HEIGHT],
        "fps": TARGET_FPS,
    }


def _ensure_started_locked():
    """Start Picamera2 if needed. Caller must hold _lock."""
    global _picam, _last_error, _streaming
    if _picam is not None:
        return True
    try:
        from picamera2 import Picamera2

        cam = Picamera2()
        config = cam.create_video_configuration(
            main={"size": (WIDTH, HEIGHT), "format": "RGB888"},
            controls={"FrameRate": float(TARGET_FPS)},
        )
        cam.configure(config)
        cam.start()
        # Warm up one frame so the first client is not blank.
        time.sleep(0.25)
        _picam = cam
        _streaming = True
        _last_error = None
        return True
    except Exception as exc:
        _picam = None
        _streaming = False
        _last_error = str(exc)
        return False


def start():
    """Open the camera for streaming/snapshots."""
    available, err = _probe_available()
    if not available:
        return False, err or "Camera unavailable"
    with _lock:
        if _ensure_started_locked():
            return True, None
        return False, _last_error or "Failed to start camera"


def stop():
    """Release the camera."""
    global _picam, _streaming, _clients
    with _lock:
        _clients = 0
        cam = _picam
        _picam = None
        _streaming = False
    if cam is not None:
        try:
            cam.stop()
        except Exception:
            pass
        try:
            cam.close()
        except Exception:
            pass
    return True, None


def _capture_jpeg_locked():
    """Capture one JPEG. Caller must hold _lock and have _picam running."""
    cam = _picam
    if cam is None:
        raise RuntimeError("Camera not started")
    array = cam.capture_array("main")
    try:
        from PIL import Image

        buf = io.BytesIO()
        Image.fromarray(array).convert("RGB").save(
            buf, format="JPEG", quality=JPEG_QUALITY, optimize=True
        )
        return buf.getvalue()
    except Exception:
        pass
    try:
        import simplejpeg

        return simplejpeg.encode_jpeg(array, quality=JPEG_QUALITY, colorspace="RGB")
    except Exception:
        pass
    # Fallback: write via picamera2 to a temp path
    path = "/tmp/arm_cam_frame.jpg"
    cam.capture_file(path)
    with open(path, "rb") as f:
        return f.read()


def snapshot_jpeg():
    """Return one JPEG frame (starts camera if needed)."""
    global _last_error
    available, err = _probe_available()
    if not available:
        return None, err or "Camera unavailable"
    with _lock:
        if not _ensure_started_locked():
            return None, _last_error or "Failed to start camera"
        try:
            return _capture_jpeg_locked(), None
        except Exception as exc:
            _last_error = str(exc)
            return None, str(exc)


def mjpeg_generator():
    """Yield MJPEG multipart chunks for Flask Response."""
    global _clients
    available, err = _probe_available()
    if not available:
        return

    with _lock:
        if not _ensure_started_locked():
            return
        _clients += 1

    boundary = b"frame"
    interval = 1.0 / max(1, TARGET_FPS)
    try:
        while True:
            with _lock:
                if _picam is None or not _streaming:
                    break
                try:
                    frame = _capture_jpeg_locked()
                except Exception:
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
            # Keep camera warm if other viewers / UI still want snapshots;
            # explicit Stop releases it.
