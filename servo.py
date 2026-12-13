"""
Web control panel for continuous-rotation servos on a PCA9685.

Install:   sudo apt install -y python3-flask
Run:       python3 servo.py
Open:      http://<pi-ip-address>:5000

See README.md for wiring, token auth, presets, sequences, and limit switches.
"""
import os

import camera
import feedback
import hardware as hw
import sequences
import track
from config import (
    CHANNELS,
    TOKEN_FILE,
    VIEWER_TOKEN_FILE,
    ensure_snaps_dir,
    load_config,
    load_or_create_token,
    load_or_create_viewer_token,
)
from web import app, set_api_token


def on_limit(ch):
    with hw.lock:
        hw.release(ch)


def main():
    cfg = load_config()
    hw.set_config(cfg)
    feedback.set_config(cfg)
    ensure_snaps_dir()
    token = load_or_create_token()
    viewer = load_or_create_viewer_token()
    set_api_token(token, viewer)

    ok = hw.init_hardware()
    with hw.lock:
        # Cut PWM immediately — do not apply an uncalibrated Stop pulse on boot.
        hw.silence_all()
        hw.set_armed(False, stop_motion=False)
    hw.start_watchdog()
    feedback.start(on_limit)

    # Remember preferred quality without opening the sensor at boot.
    try:
        camera.prefer_quality((cfg.get("ui") or {}).get("cam_quality") or "lq")
    except Exception:
        pass

    print("Operator token:", token)
    print("Viewer token:  ", viewer)
    if not os.environ.get("SERVO_TOKEN"):
        print("Token file:", TOKEN_FILE)
    if not os.environ.get("SERVO_VIEWER_TOKEN"):
        print("Viewer file:", VIEWER_TOKEN_FILE)
    labels = cfg.get("labels") or {}
    print("Joints:", ", ".join(f"{ch}:{labels.get(str(ch), ch)}" for ch in CHANNELS))
    if ok:
        print(f"PCA9685 connected at {hw.hardware['address']}")
    else:
        print(f"WARNING: no PCA9685 at {hw.hardware['address']} — UI running in demo mode")
        print("  ", hw.hardware["error"])
    print("Open http://<pi-ip>:5000 and enter the token once.")

    cam = camera.status()
    if cam.get("available"):
        print(f"Camera ready ({cam['size'][0]}x{cam['size'][1]}) — start from the UI")
    else:
        print("Camera unavailable:", cam.get("error") or "unknown")
    track.start()
    if track.opencv_available():
        print("Motion TRACK ready (off by default — enable TRACK in Settings)")
    else:
        print("Motion TRACK unavailable:", (track.status_payload().get("error") or "no OpenCV"))

    try:
        app.run(host="0.0.0.0", port=5000, threaded=True, debug=False)
    finally:
        sequences.stop()
        track.shutdown()
        camera.stop()
        feedback.shutdown()
        hw.shutdown()


if __name__ == "__main__":
    main()
